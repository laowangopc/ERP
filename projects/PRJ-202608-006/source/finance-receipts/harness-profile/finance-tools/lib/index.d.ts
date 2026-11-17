import { type ToolDefinition } from "@deepseek-ai/dsh-tools";
export interface Config {
    /** Explicit owned loopback endpoint; never discovered from model/user input. */
    coreBaseURL?: string;
}
export declare const TOOL_NAMES: readonly ["finance.list_pending_reviews", "finance.get_receipt_summary", "finance.propose_classification", "finance.explain_validation_errors", "finance.preview_monthly_package", "finance.search_policies", "finance.get_budget_status"];
export declare const name = "weizhi-finance-tools";
export declare const inject: string[];
type FetchLike = (input: string | URL | Request, init?: RequestInit) => Promise<Response>;
type RequestMethod = "GET" | "POST";
type RequestArguments = Record<string, string | number | undefined>;
export declare class LoopbackFinanceClient {
    #private;
    readonly baseUrl: string;
    constructor(options?: {
        baseUrl?: string;
        coreBaseURL?: string;
        token?: string;
        fetch?: FetchLike;
    });
    request(route: string, method: RequestMethod, args: RequestArguments, signal: AbortSignal): Promise<any>;
}
export declare function buildDefinitions(client: LoopbackFinanceClient): ToolDefinition[];
export declare function apply(ctx: {
    tools: {
        register(tool: ToolDefinition): () => void;
    };
}, config?: Config): void;
export {};
