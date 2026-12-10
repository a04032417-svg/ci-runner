import type { IDataObject, IExecuteFunctions, INodeExecutionData, INodeType, INodeTypeDescription } from 'n8n-workflow';

const ACTOR = 'dar-data~shopify-spy';

export class ShopifySpy implements INodeType {
	description: INodeTypeDescription = {
		displayName: 'Shopify Spy',
		name: 'shopifySpy',
		group: ['transform'],
		version: 1,
		description: 'Competitor intelligence for any Shopify store: best sellers, rising products, suppliers, profit, trust, alerts',
		defaults: { name: 'Shopify Spy' },
		inputs: ['main'],
		outputs: ['main'],
		credentials: [{ name: 'shopifySpyApi', required: true }],
		properties: [
			{ displayName: 'Stores', name: 'stores', type: 'string', default: '', placeholder: 'allbirds.com, bombas.com',
				description: 'Comma-separated store domains or URLs' },
			{ displayName: 'Your Store', name: 'myStore', type: 'string', default: '' },
			{ displayName: 'Level', name: 'level', type: 'options', default: 'smart',
				options: [{ name: 'Smart', value: 'smart' }, { name: 'Quick', value: 'quick' }, { name: 'Deep', value: 'deep' }] },
			{ displayName: 'Products per Store', name: 'productsPerStore', type: 'number', default: 20 },
			{ displayName: 'Only Records Of Type', name: 'recordType', type: 'options', default: '',
				options: [{ name: 'All', value: '' }, { name: 'Store Summaries', value: 'store_summary' },
					{ name: 'Products', value: 'product' }, { name: 'Changes', value: 'change_event' }] },
			{ displayName: 'Question', name: 'question', type: 'string', default: '' },
		],
	};

	async execute(this: IExecuteFunctions): Promise<INodeExecutionData[][]> {
		const creds = await this.getCredentials('shopifySpyApi');
		const out: INodeExecutionData[] = [];
		const n = this.getInputData().length || 1;
		for (let i = 0; i < n; i++) {
			const stores = (this.getNodeParameter('stores', i) as string).split(',').map((s) => s.trim()).filter(Boolean);
			const body: IDataObject = {
				stores,
				myStore: (this.getNodeParameter('myStore', i) as string) || undefined,
				level: this.getNodeParameter('level', i) as string,
				productsPerStore: this.getNodeParameter('productsPerStore', i) as number,
				question: (this.getNodeParameter('question', i) as string) || undefined,
			};
			const items = (await this.helpers.httpRequest({
				method: 'POST',
				url: `https://api.apify.com/v2/acts/${ACTOR}/run-sync-get-dataset-items`,
				qs: { token: creds.apiToken as string },
				body,
				json: true,
				timeout: 300000,
			})) as IDataObject[];
			const type = this.getNodeParameter('recordType', i) as string;
			for (const it of items) {
				if (!type || it.recordType === type) out.push({ json: it });
			}
		}
		return [out];
	}
}
