from aws_cdk import App, Environment, Aspects
from stack.core_vto_stack import CoreVTOStack
from cdk_nag import AwsSolutionsChecks, NagSuppressions
import os

app = App()

env = Environment(
    account=os.environ.get('CDK_DEFAULT_ACCOUNT'),
    region=os.environ.get('CDK_DEFAULT_REGION', 'us-east-1')
)

# Create the core stack
core_stack = CoreVTOStack(app, "CoreVTOStack", env=env)

# Add CDK Nag checks
Aspects.of(app).add(AwsSolutionsChecks(verbose=True))
# Optionally add HIPAA checks if needed
# Aspects.of(app).add(HipaaSecurityChecks(verbose=True))

# Add suppressions for acceptable violations
NagSuppressions.add_stack_suppressions(
    core_stack,
    [
        {
            "id": "AwsSolutions-IAM4",
            "reason": "LambdaBasicExecutionRole has access to create and append to any CW log groups. Although this is not ideal, it does not pose a security risk for the sample"
        },
        {
            "id": "AwsSolutions-IAM5",
            "reason": "use AWS managed policies from cdk defaults"
        },
        {
            "id": "AwsSolutions-DDB3",
            "reason": "Point-in-time recovery disabled for cost optimization in solution guidance, product and jobs table are generated on the fly and not critical. Enable PITR for critical data in production."
        },
        {
            "id": "AwsSolutions-APIG4",
            "reason": "WebSocket disconnect and default routes do not require authorization - only connect route requires API key authentication"
        }

    ]
)

app.synth()
