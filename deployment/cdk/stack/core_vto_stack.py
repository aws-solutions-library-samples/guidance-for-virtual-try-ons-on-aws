import json
import os
from aws_cdk import (
    Stack,
    Duration,
    RemovalPolicy,
    Size,
    aws_dynamodb as dynamodb,
    aws_lambda as lambda_,
    aws_lambda_event_sources as lambda_events,
    aws_s3 as s3,
    aws_apigatewayv2 as apigwv2,
    aws_apigatewayv2_integrations as apigwv2_integrations,
    aws_apigateway as apigateway,
    aws_iam as iam,
    aws_secretsmanager as secretsmanager,
    aws_stepfunctions as sfn,
    aws_stepfunctions_tasks as sfn_tasks,
    aws_sqs as sqs,
    aws_events as events,
    aws_events_targets as targets,
    custom_resources as cr,
    CfnOutput,
)
from constructs import Construct

class CoreVTOStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # S3 Bucket for access logs
        self.access_logs_bucket = s3.Bucket(
            self,
            "VTOAccessLogsBucket",
            bucket_name=f"vto-access-logs-{self.account}-{self.region}",
            removal_policy=RemovalPolicy.DESTROY,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            public_read_access=False
        )
        
        # S3 Bucket for storing images and results
        self.bucket = s3.Bucket(
            self,
            "VTOBucket",
            bucket_name=f"vto-demo-bucket-{self.account}-{self.region}",
            removal_policy=RemovalPolicy.DESTROY,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            versioned=True,  # Enable versioning for CDK Nag
            public_read_access=False,  # Explicitly disable public read access
            server_access_logs_bucket=self.access_logs_bucket,  # Enable access logging for CDK Nag
            server_access_logs_prefix="access-logs/",
            cors=[s3.CorsRule(
                allowed_methods=[s3.HttpMethods.GET, s3.HttpMethods.POST, s3.HttpMethods.PUT],
                allowed_origins=["*"],
                allowed_headers=["*"],
                max_age=3000
            )]
        )

        
        # Queue for results delivery (try-on completion notifications)
        self.results_dlq = sqs.Queue(
            self,
            "VTOResultsDLQ",
            queue_name=f"vto-results-dlq",
            retention_period=Duration.days(14),
            enforce_ssl=True  # Enforce SSL for CDK Nag
        )

        self.results_queue = sqs.Queue(
            self,
            "VTOResultsQueue",
            queue_name=f"vto-results-queue",
            visibility_timeout=Duration.minutes(6),
            dead_letter_queue=sqs.DeadLetterQueue(
                max_receive_count=3,
                queue=self.results_dlq
            ),
            enforce_ssl=True  # Enforce SSL for CDK Nag
        )
        
        # Queue for products catalog population
        self.products_dlq = sqs.Queue(
            self,
            "VTOProductsDLQ",
            queue_name=f"vto-products-dlq",
            retention_period=Duration.days(14),
            enforce_ssl=True  # Enforce SSL for CDK Nag
        )

        self.products_queue = sqs.Queue(
            self,
            "VTOProductsQueue",
            queue_name=f"vto-products-queue",
            visibility_timeout=Duration.minutes(6),
            dead_letter_queue=sqs.DeadLetterQueue(
                max_receive_count=3,
                queue=self.products_dlq
            ),
            enforce_ssl=True  # Enforce SSL for CDK Nag
        )

        # Configure S3 event notifications to SQS
        from aws_cdk import aws_s3_notifications as s3n
        
        self.bucket.add_event_notification(
            s3.EventType.OBJECT_CREATED,
            s3n.SqsDestination(self.results_queue),
            s3.NotificationKeyFilter(prefix="results/")
        )

        self.bucket.add_event_notification(
            s3.EventType.OBJECT_CREATED,
            s3n.SqsDestination(self.products_queue),
            s3.NotificationKeyFilter(prefix="products/")
        )

        # DynamoDB Table for job tracking (using 'id' as primary key to match your example)
        self.table = dynamodb.Table(
            self,
            "VTOJobsTable",
            partition_key=dynamodb.Attribute(
                name="id", type=dynamodb.AttributeType.STRING
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=RemovalPolicy.DESTROY,
            stream=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,  # Enable DynamoDB streams
            encryption=dynamodb.TableEncryption.AWS_MANAGED,  # Enable encryption for CDK Nag
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True
            ),  # Enable PITR for CDK Nag
        )
        
        # WebSocket API Gateway for real-time communication with API key support
        self.websocket_api = apigwv2.CfnApi(
            self,
            "VTOWebSocketAPI",
            name="vto-websocket-api",
            protocol_type="WEBSOCKET",
            route_selection_expression="$request.body.action",
            api_key_selection_expression="$request.header.x-api-key"
        )
        
        # Create WebSocket deployment
        self.websocket_deployment = apigwv2.CfnDeployment(
            self,
            "VTOWebSocketDeployment",
            api_id=self.websocket_api.ref
        )
        
        # WebSocket API Stage
        self.websocket_stage = apigwv2.CfnStage(
            self,
            "VTOWebSocketStage",
            api_id=self.websocket_api.ref,
            stage_name="prod",
            deployment_id=self.websocket_deployment.ref
        )
        

        # DynamoDB table for WebSocket connections (define before WebSocket functions)
        self.connections_table = dynamodb.Table(
            self,
            "VTOConnectionsTable",
            partition_key=dynamodb.Attribute(
                name="connection_id", type=dynamodb.AttributeType.STRING
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=RemovalPolicy.DESTROY,
            time_to_live_attribute="ttl",
            encryption=dynamodb.TableEncryption.AWS_MANAGED,  # Enable encryption for CDK Nag
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True
            ),  # Enable PITR for CDK Nag
        )
        
        # DynamoDB table for products catalog (define before WebSocket functions)
        self.products_table = dynamodb.Table(
            self,
            "VTOProductsTable",
            partition_key=dynamodb.Attribute(
                name="product_id", type=dynamodb.AttributeType.STRING
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=RemovalPolicy.DESTROY,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,  # Enable encryption for CDK Nag
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True
            ),  # Enable PITR for CDK Nag
        )
        
        # WebSocket Lambda functions
        websocket_connect_fn = lambda_.Function(
            self,
            "VTOWebSocketConnectFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/websocket-connect"),
            timeout=Duration.seconds(30),
            environment={
                "CONNECTIONS_TABLE_NAME": self.connections_table.table_name,
            },
            reserved_concurrent_executions=100,  # Limit concurrency for CDK Nag
        )
        
        websocket_disconnect_fn = lambda_.Function(
            self,
            "VTOWebSocketDisconnectFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/websocket-disconnect"),
            timeout=Duration.seconds(30),
            environment={
                "CONNECTIONS_TABLE_NAME": self.connections_table.table_name,
            },
        )
        
        websocket_message_fn = lambda_.Function(
            self,
            "VTOWebSocketMessageFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/websocket-message"),
            timeout=Duration.seconds(30),
            environment={
                "CONNECTIONS_TABLE_NAME": self.connections_table.table_name,
                "WEBSOCKET_API_ENDPOINT": f"wss://{self.websocket_api.ref}.execute-api.{self.region}.amazonaws.com/prod",
                "TABLE_NAME": self.table.table_name,
                "PRODUCTS_TABLE_NAME": self.products_table.table_name,
            },
        )
        
        # Grant DynamoDB permissions to WebSocket functions
        self.connections_table.grant_read_write_data(websocket_connect_fn)
        self.connections_table.grant_read_write_data(websocket_disconnect_fn)
        self.connections_table.grant_read_write_data(websocket_message_fn)
        
        # Grant additional permissions to message function for job creation
        self.table.grant_read_write_data(websocket_message_fn)
        self.products_table.grant_read_data(websocket_message_fn)
        
        # Grant WebSocket API permissions to Lambda functions
        websocket_connect_fn.add_to_role_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=["execute-api:ManageConnections"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:{self.websocket_api.ref}/*"]
            )
        )
        
        websocket_disconnect_fn.add_to_role_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=["execute-api:ManageConnections"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:{self.websocket_api.ref}/*"]
            )
        )
        
        websocket_message_fn.add_to_role_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=["execute-api:ManageConnections"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:{self.websocket_api.ref}/*"]
            )
        )
                
        # Create Lambda integrations for WebSocket routes
        connect_integration = apigwv2.CfnIntegration(
            self,
            "ConnectIntegration",
            api_id=self.websocket_api.ref,
            integration_type="AWS_PROXY",
            integration_uri=f"arn:aws:apigateway:{self.region}:lambda:path/2015-03-31/functions/{websocket_connect_fn.function_arn}/invocations"
        )
        
        disconnect_integration = apigwv2.CfnIntegration(
            self,
            "DisconnectIntegration",
            api_id=self.websocket_api.ref,
            integration_type="AWS_PROXY",
            integration_uri=f"arn:aws:apigateway:{self.region}:lambda:path/2015-03-31/functions/{websocket_disconnect_fn.function_arn}/invocations"
        )
        
        message_integration = apigwv2.CfnIntegration(
            self,
            "MessageIntegration",
            api_id=self.websocket_api.ref,
            integration_type="AWS_PROXY",
            integration_uri=f"arn:aws:apigateway:{self.region}:lambda:path/2015-03-31/functions/{websocket_message_fn.function_arn}/invocations"
        )
        
        # Add routes to WebSocket API with API key requirement
        connect_route = apigwv2.CfnRoute(
            self,
            "ConnectRoute",
            api_id=self.websocket_api.ref,
            route_key="$connect",
            api_key_required=True,
            target=f"integrations/{connect_integration.ref}"
        )
        
        disconnect_route = apigwv2.CfnRoute(
            self,
            "DisconnectRoute",
            api_id=self.websocket_api.ref,
            route_key="$disconnect",
            target=f"integrations/{disconnect_integration.ref}"
        )
        
        default_route = apigwv2.CfnRoute(
            self,
            "DefaultRoute",
            api_id=self.websocket_api.ref,
            route_key="$default",
            target=f"integrations/{message_integration.ref}"
        )
        
        # Add dependencies for deployment
        self.websocket_deployment.node.add_dependency(connect_route)
        self.websocket_deployment.node.add_dependency(disconnect_route)
        self.websocket_deployment.node.add_dependency(default_route)
        
        step_function_task = sfn.Succeed(
            self,
            "VTOProcessingComplete",
            comment="VTO processing completed via DynamoDB streams"
        )

        # Define the Step Functions state machine
        update_job_status = sfn_tasks.DynamoUpdateItem(
            self,
            "UpdateJobStatus",
            table=self.table,
            key={
                "id": sfn_tasks.DynamoAttributeValue.from_string(sfn.JsonPath.string_at("$.jobId"))
            },
            update_expression="SET #status = :status, #updated_at = :updated_at",
            expression_attribute_names={
                "#status": "status",
                "#updated_at": "updated_at"
            },
            expression_attribute_values={
                ":status": sfn_tasks.DynamoAttributeValue.from_string("processing"),
                ":updated_at": sfn_tasks.DynamoAttributeValue.from_string(sfn.JsonPath.string_at("$$.State.EnteredTime"))
            }
        )

        update_completion = sfn_tasks.DynamoUpdateItem(
            self,
            "UpdateCompletion",
            table=self.table,
            key={
                "id": sfn_tasks.DynamoAttributeValue.from_string(sfn.JsonPath.string_at("$.Payload.jobId"))
            },
            update_expression="SET #status = :status, #completed_at = :completed_at",
            expression_attribute_names={
                "#status": "status",
                "#completed_at": "completed_at"
            },
            expression_attribute_values={
                ":status": sfn_tasks.DynamoAttributeValue.from_string("completed"),
                ":completed_at": sfn_tasks.DynamoAttributeValue.from_string(sfn.JsonPath.string_at("$$.State.EnteredTime"))
            }
        )

        # Send error notification to SQS for WebSocket delivery
        send_error_notification = sfn_tasks.SqsSendMessage(
            self,
            "SendErrorNotification",
            queue=self.results_queue,
            message_body=sfn.TaskInput.from_object({
                "jobId.$": "$$.Execution.Input.jobId",
                "connectionId.$": "$$.Execution.Input.connectionId",
                "status": "error",
                "error.$": "$.Cause",
                "eventType": "error"
            })
        )
        
        handle_error = sfn_tasks.DynamoUpdateItem(
            self,
            "HandleError",
            table=self.table,
            key={
                "id": sfn_tasks.DynamoAttributeValue.from_string(sfn.JsonPath.string_at("$$.Execution.Input.jobId"))
            },
            update_expression="SET #status = :status, #error_message = :error_message",
            expression_attribute_names={
                "#status": "status",
                "#error_message": "error_message"
            },
            expression_attribute_values={
                ":status": sfn_tasks.DynamoAttributeValue.from_string("error"),
                ":error_message": sfn_tasks.DynamoAttributeValue.from_string(sfn.JsonPath.string_at("$.Cause"))
            },
            result_path="$.DynamoResult"
        ).next(send_error_notification)

        # Canvas Processing Lambda for Step Functions
        canvas_processor_fn = lambda_.Function(
            self,
            "VTOCanvasProcessorFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/canvas-processor"),
            timeout=Duration.minutes(5),
            memory_size=1024,
            environment={
                "TABLE_NAME": self.table.table_name,
                "BUCKET_NAME": self.bucket.bucket_name,
                "WEBSOCKET_API_ENDPOINT": f"wss://{self.websocket_api.ref}.execute-api.{self.region}.amazonaws.com/prod",
            },
        )
        
        # Grant permissions to Canvas processor
        self.table.grant_read_write_data(canvas_processor_fn)
        self.bucket.grant_read_write(canvas_processor_fn)
        
        # Grant Bedrock access for Nova Canvas
        canvas_processor_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=["arn:aws:bedrock:*::foundation-model/amazon.nova-canvas-v1:0"],
            )
        )
        
        # Grant WebSocket API permissions
        canvas_processor_fn.add_to_role_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=["execute-api:ManageConnections"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:{self.websocket_api.ref}/*"]
            )
        )

        # The actual Canvas processing step
        process_canvas = sfn_tasks.LambdaInvoke(
            self,
            "ProcessCanvas",
            lambda_function=canvas_processor_fn,
            payload=sfn.TaskInput.from_object({
                "jobId.$": "$.jobId",
                "modelImageS3Url.$": "$.modelImageS3Url", 
                "productImageS3Url.$": "$.productImageS3Url",
                "connectionId.$": "$.connectionId"
            }),
            retry_on_service_exceptions=True
        )
        
        # Workflow: Process Canvas -> Update DynamoDB to completed
        definition = process_canvas.add_catch(
            handle_error,
            errors=["States.ALL"]
        ).next(update_completion)

        # Create CloudWatch Log Group for Step Functions
        from aws_cdk import aws_logs as logs
        
        step_functions_log_group = logs.LogGroup(
            self,
            "VTOStepFunctionsLogGroup",
            log_group_name=f"/aws/stepfunctions/vto-processing",
            removal_policy=RemovalPolicy.DESTROY,
            retention=logs.RetentionDays.ONE_WEEK
        )
        
        self.state_machine = sfn.StateMachine(
            self,
            "VTOProcessingStateMachine",
            state_machine_name=f"vto-processing",
            definition_body=sfn.DefinitionBody.from_chainable(definition),
            timeout=Duration.minutes(15),
            tracing_enabled=True,  # Enable X-Ray tracing for CDK Nag
            logs=sfn.LogOptions(
                destination=step_functions_log_group,
                level=sfn.LogLevel.ALL,  # Log ALL events for CDK Nag
                include_execution_data=True
            )
        )

        # DynamoDB Stream Trigger Lambda to start Step Functions
        stream_trigger_fn = lambda_.Function(
            self,
            "VTOStreamTriggerFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/stream-trigger"),
            timeout=Duration.seconds(30),
            environment={
                "STATE_MACHINE_ARN": self.state_machine.state_machine_arn,
            },
        )
        
        # Add DynamoDB Stream as event source
        stream_trigger_fn.add_event_source(
            lambda_events.DynamoEventSource(
                self.table,
                starting_position=lambda_.StartingPosition.LATEST,
                batch_size=10,
                max_batching_window=Duration.seconds(5),
                retry_attempts=3
            )
        )
        
        # Grant permissions to start Step Functions execution
        self.state_machine.grant_start_execution(stream_trigger_fn)

        # Grant Step Functions permissions to access DynamoDB
        self.table.grant_read_write_data(self.state_machine)

        # Grant EventBridge permissions to invoke Step Functions
        self.state_machine.grant_start_execution(iam.ServicePrincipal("events.amazonaws.com"))

        # S3 Result Handler Lambda (processes try-on completion notifications)
        s3_result_handler_fn = lambda_.Function(
            self,
            "VTOS3ResultHandlerFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/s3-result-handler"),
            timeout=Duration.minutes(2),
            environment={
                "TABLE_NAME": self.table.table_name,
                "WEBSOCKET_API_ENDPOINT": f"wss://{self.websocket_api.ref}.execute-api.{self.region}.amazonaws.com/prod",
            },
        )
        
        # S3 Products Handler Lambda (processes product catalog population)
        s3_products_handler_fn = lambda_.Function(
            self,
            "VTOS3ProductsHandlerFunction",
            runtime=lambda_.Runtime.PYTHON_3_13,
            handler="handler.lambda_handler",
            code=lambda_.Code.from_asset("../lambdas/s3-products-handler"),
            timeout=Duration.minutes(2),
            environment={
                "PRODUCTS_TABLE_NAME": self.products_table.table_name,
            },
        )
        
        # Add SQS triggers
        s3_result_handler_fn.add_event_source_mapping(
            "ResultsQueueTrigger",
            event_source_arn=self.results_queue.queue_arn,
            batch_size=10,
            max_batching_window=Duration.seconds(5),
        )
        
        s3_products_handler_fn.add_event_source_mapping(
            "ProductsQueueTrigger",
            event_source_arn=self.products_queue.queue_arn,
            batch_size=10,
            max_batching_window=Duration.seconds(5),
        )
        
        # Grant permissions to result handler
        self.table.grant_read_write_data(s3_result_handler_fn)
        self.bucket.grant_read(s3_result_handler_fn)
        self.results_queue.grant_consume_messages(s3_result_handler_fn)
        
        # Grant permissions to products handler
        self.products_table.grant_read_write_data(s3_products_handler_fn)
        self.bucket.grant_read(s3_products_handler_fn)
        self.products_queue.grant_consume_messages(s3_products_handler_fn)
        
        # Grant WebSocket API permissions to result handler
        s3_result_handler_fn.add_to_role_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=["execute-api:ManageConnections"],
                resources=[f"arn:aws:execute-api:{self.region}:{self.account}:{self.websocket_api.ref}/*"]
            )
        )

        # Create API Key for WebSocket authentication
        self.websocket_api_key = apigateway.CfnApiKey(
            self,
            "VTOWebSocketApiKey",
            name="vto-websocket-api-key",
            enabled=True
        )
        
        # Create Usage Plan for WebSocket API
        self.websocket_usage_plan = apigateway.CfnUsagePlan(
            self,
            "VTOWebSocketUsagePlan",
            api_stages=[apigateway.CfnUsagePlan.ApiStageProperty(
                api_id=self.websocket_api.ref,
                stage="prod"
            )],
            throttle=apigateway.CfnUsagePlan.ThrottleSettingsProperty(
                burst_limit=100,
                rate_limit=50
            )
        )
        
        self.websocket_usage_plan.node.add_dependency(self.websocket_stage)
        
        # Associate API Key with Usage Plan
        apigateway.CfnUsagePlanKey(
            self,
            "VTOWebSocketUsagePlanKey",
            key_id=self.websocket_api_key.ref,
            key_type="API_KEY",
            usage_plan_id=self.websocket_usage_plan.ref
        )

        # Outputs

        CfnOutput(
            self,
            "BucketName",
            value=self.bucket.bucket_name,
            description="S3 Bucket Name (for Amplify Storage Browser)",
            export_name=f"{self.stack_name}-BucketName",
        )

        CfnOutput(
            self,
            "TableName",
            value=self.table.table_name,
            description="DynamoDB Table Name",
            export_name=f"{self.stack_name}-TableName",
        )

        CfnOutput(
            self,
            "WebSocketApiId",
            value=self.websocket_api.ref,
            description="WebSocket API ID",
            export_name=f"{self.stack_name}-WebSocketApiId",
        )

        CfnOutput(
            self,
            "WebSocketApiEndpoint",
            value=f"wss://{self.websocket_api.ref}.execute-api.{self.region}.amazonaws.com/prod",
            description="WebSocket API Endpoint",
            export_name=f"{self.stack_name}-WebSocketApiEndpoint",
        )

        CfnOutput(
            self,
            "ConnectionsTableName",
            value=self.connections_table.table_name,
            description="WebSocket Connections Table Name",
            export_name=f"{self.stack_name}-ConnectionsTableName",
        )

        CfnOutput(
            self,
            "StateMachineArn",
            value=self.state_machine.state_machine_arn,
            description="Step Functions State Machine ARN",
            export_name=f"{self.stack_name}-StateMachineArn",
        )

        CfnOutput(
            self,
            "ResultsQueueUrl",
            value=self.results_queue.queue_url,
            description="SQS Queue URL for Results Processing",
            export_name=f"{self.stack_name}-ResultsQueueUrl",
        )

        CfnOutput(
            self,
            "ProductsQueueUrl",
            value=self.products_queue.queue_url,
            description="SQS Queue URL for Products Processing",
            export_name=f"{self.stack_name}-ProductsQueueUrl",
        )
        
        CfnOutput(
            self,
            "ProductsTableName",
            value=self.products_table.table_name,
            description="DynamoDB Products Table Name",
            export_name=f"{self.stack_name}-ProductsTableName",
        )

        # Output the API Key ID
        CfnOutput(
            self,
            "WebSocketApiKey",
            value=self.websocket_api_key.ref,
            description="WebSocket API Key ID (use AWS CLI to get the actual key value)",
            export_name=f"{self.stack_name}-WebSocketApiKey",
        )