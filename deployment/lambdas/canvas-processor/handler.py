import json
import os
import boto3
import base64
import logging
from datetime import datetime
from random import randint

# Initialize AWS clients
s3 = boto3.client('s3')
bedrock = boto3.client('bedrock-runtime', region_name='us-east-1')
dynamodb = boto3.resource('dynamodb')  # Only for reading job data
apigateway = None  # Will be initialized when needed for WebSocket notifications

logging.basicConfig(format="[%(levelname)s] %(message)s", level=logging.INFO)

def send_websocket_message(connection_id, message):
    """Send message to WebSocket connection"""
    global apigateway
    
    if not apigateway:
        # Initialize API Gateway client with WebSocket endpoint
        websocket_endpoint = os.environ.get('WEBSOCKET_API_ENDPOINT', '').replace('wss://', 'https://')
        if websocket_endpoint:
            apigateway = boto3.client('apigatewaymanagementapi', endpoint_url=websocket_endpoint)
    
    if not apigateway or not connection_id:
        print(f"Cannot send WebSocket message - missing apigateway or connection_id")
        return
    
    try:
        apigateway.post_to_connection(
            ConnectionId=connection_id,
            Data=json.dumps(message)
        )
        print(f"Sent WebSocket message to {connection_id}: {message.get('action', 'unknown')}")
    except Exception as e:
        print(f"Error sending WebSocket message: {str(e)}")

# Canvas processor should not send WebSocket notifications
# All notifications will be handled by the result handler after S3 storage

def process_try_on(job_data):
    """Process try-on request using Amazon Nova Canvas API (Step Functions handles DynamoDB updates)"""
    try:
        job_id = job_data['id']
        connection_id = job_data.get('connection_id')
        bucket_name = os.environ['BUCKET_NAME']
        
        # Canvas processor focuses only on processing, no status notifications
        
        # Extract image URLs and parameters
        model_image_url = job_data.get('model_picture_s3_url')
        product_image_url = job_data.get('product_picture_s3_url')
        parameters = job_data.get('parameters', {})
        
        if not model_image_url or not product_image_url:
            raise Exception("Missing required image URLs")

        # Get model image (source)
        print(f"Getting model image from URL: {model_image_url}")
        try:
            # Extract S3 key from URL - handle both s3:// URLs and direct keys
            if model_image_url.startswith('s3://'):
                # Parse s3://bucket/key format
                parts = model_image_url.replace('s3://', '').split('/', 1)
                model_key = parts[1] if len(parts) > 1 else parts[0]
            else:
                # Direct key or path
                model_key = model_image_url
            
            print(f"Using S3 key: {model_key}")
            source_response = s3.get_object(Bucket=bucket_name, Key=model_key)
            source_bytes = source_response['Body'].read()
            source_b64 = base64.b64encode(source_bytes).decode('utf-8')
            print("Successfully retrieved model image")
        except Exception as e:
            print(f"Error getting model image: {str(e)}")
            raise Exception(f"Could not retrieve model image: {str(e)}")

        # Get product image (reference)
        print(f"Getting product image from URL: {product_image_url}")
        try:
            # Extract S3 key from URL - handle both s3:// URLs and direct keys
            if product_image_url.startswith('s3://'):
                # Parse s3://bucket/key format
                parts = product_image_url.replace('s3://', '').split('/', 1)
                product_key = parts[1] if len(parts) > 1 else parts[0]
            else:
                # Direct key or path
                product_key = product_image_url
            
            print(f"Using S3 key: {product_key}")
            reference_response = s3.get_object(Bucket=bucket_name, Key=product_key)
            reference_bytes = reference_response['Body'].read()
            reference_b64 = base64.b64encode(reference_bytes).decode('utf-8')
            print("Successfully retrieved product image")
        except Exception as e:
            print(f"Error getting product image: {str(e)}")
            raise Exception(f"Could not retrieve product image: {str(e)}")
        
        # Send analyzing status
        update_job_status(job_id, "analyzing", connection_id)

        # Build Nova Canvas API request
        virtual_try_on_params = {
            "sourceImage": source_b64,
            "referenceImage": reference_b64,
            "maskType": parameters.get("maskType", "GARMENT"),
            "mergeStyle": parameters.get("mergeStyle", "BALANCED")
        }
        
        # Add mask-specific parameters
        mask_type = parameters.get("maskType", "GARMENT")
        if mask_type == "GARMENT":
            garment_mask = {
                "garmentClass": parameters.get("garmentClass", "TOP")
            }
            virtual_try_on_params["garmentBasedMask"] = garment_mask
        
        # Build image generation config
        image_gen_config = {
            "numberOfImages": 1,
            "quality": parameters.get("quality", "standard"),
            "cfgScale": parameters.get("cfgScale", 4.0),
            "seed": randint(0, 2147483646)
        }
        
        inference_params = {
            "taskType": "VIRTUAL_TRY_ON",
            "virtualTryOnParams": virtual_try_on_params,
            "imageGenerationConfig": image_gen_config
        }

        # Send generating status
        update_job_status(job_id, "generating", connection_id)
        
        # Call Nova Canvas API via Bedrock
        print("Calling Nova Canvas API via Bedrock...")
        try:
            response = bedrock.invoke_model(
                modelId="amazon.nova-canvas-v1:0",
                contentType="application/json",
                accept="application/json",
                body=json.dumps(inference_params)
            )
            
            response_body = json.loads(response["body"].read().decode("utf-8"))
            
            # Check for errors
            if "error" in response_body:
                error_msg = f"Nova Canvas API error: {response_body['error']}"
                print(error_msg)
                raise Exception(error_msg)
            
            # Get generated image
            if "images" in response_body and len(response_body["images"]) > 0:
                result_b64 = response_body["images"][0]
                print(f"Successfully received result image")
                
                # Save result to S3
                result_key = f"results/{job_id}-{int(datetime.now().timestamp())}.jpg"
                print(f"Saving result to S3: {bucket_name}/{result_key}")
                
                s3.put_object(
                    Bucket=bucket_name,
                    Key=result_key,
                    Body=base64.b64decode(result_b64),
                    ContentType='image/jpeg'
                )
                
                print(f"Successfully processed job {job_id}")
                return {
                    'success': True,
                    'result_s3_key': result_key,
                    'message': 'VTO processing completed successfully'
                }
                
            else:
                error_msg = "No images returned from Nova Canvas API"
                print(error_msg)
                raise Exception(error_msg)
                
        except Exception as e:
            error_msg = f"Error calling Nova Canvas API: {str(e)}"
            print(error_msg)
            raise Exception(error_msg)
            
    except Exception as e:
        error_msg = f"Error in process_try_on: {str(e)}"
        print(error_msg)
        # Send error notification to WebSocket
        send_status_notification(job_data['id'], "error", job_data.get('connection_id'), error_msg)
        # Re-raise for Step Functions to handle
        raise Exception(error_msg)

def lambda_handler(event, context):
    """Handle VTO processing called by Step Functions (DynamoDB updates handled by Step Functions)"""
    try:
        print(f"Canvas processor invoked with event: {json.dumps(event, default=str)}")
        print(f"Event keys: {list(event.keys()) if isinstance(event, dict) else 'Not a dict'}")
        
        # Extract job ID from Step Functions input
        job_id = event.get('jobId')
        if not job_id:
            print(f"No jobId found. Event content: {event}")
            print(f"Event type: {type(event)}")
            # Try alternative keys that Step Functions might use
            if isinstance(event, dict):
                for key, value in event.items():
                    print(f"Key: {key}, Value: {value}, Type: {type(value)}")
            raise Exception(f"No jobId provided in Step Functions input. Received: {event}")
        
        # Get job data from DynamoDB
        table = dynamodb.Table(os.environ['TABLE_NAME'])
        response = table.get_item(Key={'id': job_id})
        
        if 'Item' not in response:
            raise Exception(f"Job {job_id} not found in database")
        
        job_data = response['Item']
        print(f"Processing job: {json.dumps(job_data, default=str)}")
        
        # Process the try-on job (returns result or raises exception)
        result = process_try_on(job_data)
        
        print(f"Job {job_id} processed successfully")
        return {
            'statusCode': 200,
            'jobId': job_id,
            'success': True,
            'result': result,
            'message': 'Canvas processing completed successfully'
        }
            
    except Exception as e:
        print(f"Canvas processing error: {str(e)}")
        # Let Step Functions handle the error and DynamoDB updates
        raise Exception(f"Canvas processing failed: {str(e)}")