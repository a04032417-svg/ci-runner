import type { ICredentialType, INodeProperties } from 'n8n-workflow';

export class ShopifySpyApi implements ICredentialType {
	name = 'shopifySpyApi';
	displayName = 'Shopify Spy (Apify) API';
	documentationUrl = 'https://docs.apify.com/platform/integrations/api';
	properties: INodeProperties[] = [
		{ displayName: 'Apify API Token', name: 'apiToken', type: 'string', typeOptions: { password: true }, default: '' },
	];
}
