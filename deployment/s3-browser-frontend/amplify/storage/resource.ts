import { defineStorage } from '@aws-amplify/backend';

// Minimal storage definition - will be overridden to use CDK bucket
export const storage = defineStorage({
    name: 'tempStorageBucket',
    isDefault: true,
    access: (allow) => ({
        'public/*': [
            allow.authenticated.to(['read', 'write', 'delete']),
        ]
    })
});




