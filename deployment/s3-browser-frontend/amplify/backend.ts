import { defineBackend } from '@aws-amplify/backend';
import { Effect, Policy, PolicyStatement } from 'aws-cdk-lib/aws-iam';
import { Bucket } from 'aws-cdk-lib/aws-s3';
import { auth } from './auth/resource';

const backend = defineBackend({
  auth,
});

const customBucketStack = backend.createStack('custom-bucket-stack');

// Import existing CDK bucket
const customBucket = Bucket.fromBucketAttributes(customBucketStack, 'VTOBucket', {
  bucketArn: 'arn:aws:s3:::vto-demo-bucket-{your-account-number}-{region}}',
  region: '{region}'
});

backend.addOutput({
  storage: {
    aws_region: customBucket.env.region,
    bucket_name: customBucket.bucketName,
    buckets: [{
      aws_region: customBucket.env.region,
      bucket_name: customBucket.bucketName,
      name: customBucket.bucketName,
      paths: {
        'models/*': {
          authenticated: ['get', 'list', 'write', 'delete'],
        },
        'products/*': {
          authenticated: ['get', 'list', 'write', 'delete'],
        },
        'results/*': {
          authenticated: ['get', 'list'], // Results are generated, users can only read
        },
        'masks/*': {
          authenticated: ['get', 'list', 'write', 'delete'],
        }
      },
    }]
  },
});

// Define inline policy for authenticated users to access the CDK bucket
const authPolicy = new Policy(backend.stack, 'customBucketAuthPolicy', {
  statements: [
    new PolicyStatement({
      effect: Effect.ALLOW,
      actions: [
        's3:GetObject',
        's3:PutObject',
        's3:DeleteObject'
      ],
      resources: [
        `${customBucket.bucketArn}/models/*`,
        `${customBucket.bucketArn}/products/*`,
        `${customBucket.bucketArn}/results/*`,
        `${customBucket.bucketArn}/masks/*`      ],
    }),
    new PolicyStatement({
      effect: Effect.ALLOW,
      actions: ['s3:ListBucket'],
      resources: [
        `${customBucket.bucketArn}`,
        `${customBucket.bucketArn}/*`
      ],
      conditions: {
        StringLike: {
          's3:prefix': [
            'models/*', 'models/',
            'products/*', 'products/',
            'results/*', 'results/',
            'masks/*', 'masks/'
          ],
        },
      },
    }),
  ],
});

// Attach the policy to the authenticated user role
backend.auth.resources.authenticatedUserIamRole.attachInlinePolicy(authPolicy);
