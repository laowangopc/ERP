import { defineTool } from "@deepseek-ai/dsh-tools";
const BASE_URL = "http://127.0.0.1:8765/api/v1/harness";
const TOKEN_ENV = "WZ_FINANCE_HARNESS_TOKEN";
function coreEndpoint(value) {
    if (typeof value !== "string")
        throw new Error("finance core URL is invalid");
    const match = /^http:\/\/127\.0\.0\.1:([1-9][0-9]{0,4})$/.exec(value);
    if (!match || match[0] !== value || Number(match[1]) > 65535) {
        throw new Error("finance core URL must be an exact HTTP loopback endpoint");
    }
    return `${value}/api/v1/harness`;
}
const DOCUMENT_KINDS = [
    "ordinary_invoice",
    "special_invoice_candidate",
    "transport",
    "hotel_dining",
    "retail_office_platform",
    "bank_payment",
    "other",
];
const EXPENSE_CATEGORIES = [
    "travel",
    "lodging",
    "meals",
    "office",
    "retail",
    "banking",
    "other",
];
export const TOOL_NAMES = [
    "finance.list_pending_reviews",
    "finance.get_receipt_summary",
    "finance.propose_classification",
    "finance.explain_validation_errors",
    "finance.preview_monthly_package",
    "finance.search_policies",
    "finance.get_budget_status",
];
export const name = "weizhi-finance-tools";
export const inject = ["tools"];
export class LoopbackFinanceClient {
    baseUrl;
    #token;
    #fetch;
    constructor(options = {}) {
        if (options.baseUrl !== undefined && options.baseUrl !== BASE_URL) {
            throw new Error("finance Harness base URL must remain loopback-only");
        }
        this.baseUrl = coreEndpoint(options.coreBaseURL === undefined ? "http://127.0.0.1:8765" : options.coreBaseURL);
        const token = options.token ?? process.env[TOKEN_ENV];
        if (typeof token !== "string" || token.trim().length === 0) {
            throw new Error("finance Harness token is unavailable");
        }
        this.#token = token;
        this.#fetch = options.fetch ?? fetch;
    }
    async request(route, method, args, signal) {
        if (!route.startsWith("/") || route.includes("?") || route.includes("..")) {
            throw new Error("finance Harness route is invalid");
        }
        const url = new URL(`${this.baseUrl}${route}`);
        const init = {
            method,
            redirect: "error",
            headers: {
                authorization: `Bearer ${this.#token}`,
                accept: "application/json",
            },
            signal,
        };
        if (method === "GET") {
            for (const [key, value] of Object.entries(args)) {
                if (value !== undefined)
                    url.searchParams.set(key, String(value));
            }
        }
        else {
            init.headers = { ...init.headers, "content-type": "application/json" };
            init.body = JSON.stringify(args);
        }
        const response = await this.#fetch(url, init);
        if (!response.ok) {
            throw new Error(`finance Harness request failed with status ${response.status}`);
        }
        return await response.json();
    }
}
const uuidParameter = {
    type: "string",
    required: true,
    description: "Canonical receipt UUID selected from a finance summary.",
};
const periodParameter = {
    type: "string",
    required: true,
    description: "Controlled accounting period in YYYY-MM form.",
};
const optionalString = {
    oneOf: [{ type: "string" }, { type: "null" }],
};
const optionalCurrency = {
    oneOf: [{ type: "string", const: "CNY" }, { type: "null" }],
};
const optionalFen = {
    oneOf: [{ type: "integer" }, { type: "null" }],
};
const receiptSummaryProperties = {
    receipt_id: { type: "string", required: true },
    state: { type: "string", required: true },
    row_version: { type: "integer", required: true },
    document_kind: { ...optionalString, required: true },
    expense_category_candidate: { ...optionalString, required: true },
    period: { ...optionalString, required: true },
    currency: { ...optionalCurrency, required: true },
    total_fen: { ...optionalFen, required: true },
};
const outputSchemas = {
    pending: {
        type: "object",
        additionalProperties: false,
        properties: {
            items: {
                type: "array",
                required: true,
                items: {
                    type: "object",
                    additionalProperties: false,
                    properties: receiptSummaryProperties,
                },
            },
            page: { type: "integer", required: true },
            page_size: { type: "integer", required: true },
            total: { type: "integer", required: true },
        },
    },
    summary: {
        type: "object",
        additionalProperties: false,
        properties: {
            receipt_id: { type: "string", required: true },
            state: { type: "string", required: true },
            row_version: { type: "integer", required: true },
            candidate: {
                type: "object",
                additionalProperties: false,
                required: true,
                properties: {
                    document_kind: { ...optionalString, required: true },
                    expense_category_candidate: {
                        ...optionalString,
                        required: true,
                    },
                    issue_date: { ...optionalString, required: true },
                    currency: { ...optionalCurrency, required: true },
                    total_fen: { ...optionalFen, required: true },
                },
            },
            validation_error_codes: {
                type: "array",
                items: { type: "string" },
                required: true,
            },
            has_candidate: { type: "boolean" },
            ocr_excerpt: optionalString,
            ocr_excerpt_status: { type: "string", enum: ["redacted", "unavailable", "no_safe_excerpt"] },
            evidence_references: {
                type: "array",
                items: {
                    type: "object", additionalProperties: false,
                    properties: {
                        kind: { type: "string", enum: ["receipt", "ocr_attempt"], required: true },
                        receipt_id: { type: "string", required: true },
                        attempt_id: { type: "string" },
                    },
                },
            },
        },
    },
    proposal: {
        type: "object",
        additionalProperties: false,
        properties: {
            receipt_id: { type: "string", required: true },
            input_version: { type: "integer", required: true },
            candidate_id: { type: "string", required: true },
            status: { type: "string", const: "candidate_created", required: true },
        },
    },
    errors: {
        type: "object",
        additionalProperties: false,
        properties: {
            receipt_id: { type: "string", required: true },
            input_version: { type: "integer", required: true },
            errors: {
                type: "array",
                required: true,
                items: {
                    type: "object",
                    additionalProperties: false,
                    properties: {
                        code: { type: "string", required: true },
                        message: { type: "string", required: true },
                    },
                },
            },
        },
    },
    preview: {
        type: "object",
        additionalProperties: false,
        properties: {
            period: { type: "string", required: true },
            eligible_count: { type: "integer", required: true },
            blocked_receipt_count: { type: "integer", required: true },
            blockers: {
                type: "array",
                required: true,
                items: {
                    type: "object",
                    additionalProperties: false,
                    properties: {
                        code: { type: "string", required: true },
                        count: { type: "integer", required: true },
                    },
                },
            },
        },
    },
    policies: {
        type: "object",
        additionalProperties: false,
        properties: {
            topic: { ...optionalString, required: true },
            query: { type: "string" },
            domain: { type: "string", enum: ["technical_guidance", "approved_policy"] },
            status: { type: "string", enum: ["ok", "no_registered_sources"] },
            candidates: {
                type: "array",
                required: true,
                items: {
                    type: "object",
                    additionalProperties: false,
                    properties: {
                        policy_id: { type: "string", required: true },
                        title: { type: "string", required: true },
                        status: { type: "string", const: "candidate", required: true },
                        effective_date: { ...optionalString, required: true },
                        summary: { type: "string", required: true },
                        source_id: { type: "string" },
                        source_title: { type: "string" },
                        source_status: { type: "string" },
                        source_date: optionalString,
                        version: { type: "string" },
                        source_digest: { type: "string" },
                        section: { type: "string" },
                    },
                },
            },
        },
    },
    budget: {
        type: "object",
        additionalProperties: false,
        properties: {
            total_fen: { type: "integer", required: true },
            used_fen: { type: "integer" },
            reserved_fen: { type: "integer" },
            warning: { type: "boolean", required: true },
            hard_stopped: { type: "boolean", required: true },
            warning_threshold_fen: { type: "integer", required: true },
            hard_limit_fen: { type: "integer", required: true },
        },
    },
};
const renderJson = (_args, value) => [
    { type: "text", text: JSON.stringify(value) },
];
export function buildDefinitions(client) {
    return [
        defineTool({
            name: TOOL_NAMES[0],
            description: "List desensitized summaries of receipts awaiting human review.",
            parameters: {
                state: {
                    type: "string",
                    enum: ["REVIEW_REQUIRED", "OCR_FAILED_REVIEW", "MANUAL_ONLY"],
                    required: true,
                },
                period: { type: "string", description: "Optional YYYY-MM filter; omit to include unresolved dates." },
                page: { type: "integer" },
                page_size: { type: "integer" },
            },
            output: { schema: outputSchemas.pending, render: renderJson },
            timeoutMs: 30_000,
            execute: (args, exec) => client.request("/list_pending_reviews", "GET", {
                state: args.state,
                period: args.period,
                page: args.page,
                page_size: args.page_size,
            }, exec.signal),
        }),
        defineTool({
            name: TOOL_NAMES[1],
            description: "Get one desensitized receipt candidate summary.",
            parameters: { receipt_id: uuidParameter },
            output: { schema: outputSchemas.summary, render: renderJson },
            timeoutMs: 30_000,
            execute: (args, exec) => client.request(`/get_receipt_summary/${encodeURIComponent(args.receipt_id)}`, "GET", {}, exec.signal),
        }),
        defineTool({
            name: TOOL_NAMES[2],
            description: "Append a controlled classification candidate for human review.",
            parameters: {
                receipt_id: uuidParameter,
                input_version: { type: "integer", required: true },
                document_kind: {
                    type: "string",
                    enum: DOCUMENT_KINDS,
                    required: true,
                },
                expense_category_candidate: {
                    type: "string",
                    enum: EXPENSE_CATEGORIES,
                    required: true,
                },
            },
            output: { schema: outputSchemas.proposal, render: renderJson },
            timeoutMs: 30_000,
            execute: (args, exec) => {
                return client.request(`/propose_classification/${encodeURIComponent(args.receipt_id)}`, "POST", {
                    input_version: args.input_version,
                    document_kind: args.document_kind,
                    expense_category_candidate: args.expense_category_candidate,
                }, exec.signal);
            },
        }),
        defineTool({
            name: TOOL_NAMES[3],
            description: "Explain controlled validation codes without revealing evidence.",
            parameters: {
                receipt_id: uuidParameter,
                input_version: { type: "integer", required: true },
            },
            output: { schema: outputSchemas.errors, render: renderJson },
            timeoutMs: 30_000,
            execute: (args, exec) => client.request(`/explain_validation_errors/${encodeURIComponent(args.receipt_id)}`, "GET", { input_version: args.input_version }, exec.signal),
        }),
        defineTool({
            name: TOOL_NAMES[4],
            description: "Preview monthly package eligibility and aggregate blockers only.",
            parameters: { period: periodParameter },
            output: { schema: outputSchemas.preview, render: renderJson },
            timeoutMs: 30_000,
            execute: (args, exec) => client.request("/preview_monthly_package", "GET", { period: args.period }, exec.signal),
        }),
        defineTool({
            name: TOOL_NAMES[5],
            description: "Search registered, versioned technical guidance or approved policies. Technical references are not approved tax rules; no registered policies returns an explicit empty result. Use query/domain, or legacy topic alone.",
            parameters: {
                query: { type: "string", description: "1-120 characters; literal query without control characters." },
                domain: { type: "string", enum: ["technical_guidance", "approved_policy"] },
                topic: {
                    type: "string",
                    enum: [
                        "classification_boundary",
                        "review_boundary",
                        "archive_boundary",
                        "budget_boundary",
                    ],
                },
            },
            output: { schema: outputSchemas.policies, render: renderJson },
            timeoutMs: 30_000,
            execute: (args, exec) => {
                if ((args.query === undefined) === (args.topic === undefined)) {
                    throw new Error("finance policy search requires query or legacy topic");
                }
                if (args.query !== undefined && (!args.query.trim() || args.query.length > 120 || /\p{C}/u.test(args.query))) {
                    throw new Error("finance policy search query is invalid");
                }
                return client.request("/search_policies", "GET", { topic: args.topic, query: args.query, domain: args.domain }, exec.signal);
            },
        }),
        defineTool({
            name: TOOL_NAMES[6],
            description: "Read provider cost totals and the configured warning/hard stop.",
            parameters: {},
            output: { schema: outputSchemas.budget, render: renderJson },
            timeoutMs: 30_000,
            execute: (_args, exec) => client.request("/get_budget_status", "GET", {}, exec.signal),
        }),
    ];
}
export function apply(ctx, config = {}) {
    const client = new LoopbackFinanceClient({ coreBaseURL: config.coreBaseURL });
    for (const definition of buildDefinitions(client)) {
        ctx.tools.register(definition);
    }
}
