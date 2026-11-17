import { Context } from "@deepseek-ai/cordis";
import SystemPrompt from "@deepseek-ai/dsh-system-prompt";
import ToolRuntime, { validateJsonSchemaValue } from "@deepseek-ai/dsh-tools";
import { describe, expect, it, vi } from "vitest";

import {
  LoopbackFinanceClient,
  TOOL_NAMES,
  apply,
  buildDefinitions,
} from "../src/index.js";


describe("finance whitelist", () => {
  it("HC-009 supports only an explicit exact loopback core port", async () => {
    const fake=vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      expect(String(input)).toBe("http://127.0.0.1:18765/api/v1/harness/get_budget_status");
      expect(init?.redirect).toBe("error");
      return new Response("{}");
    });
    const client=new LoopbackFinanceClient({coreBaseURL:"http://127.0.0.1:18765",token:"synthetic-node-token",fetch:fake});
    await client.request("/get_budget_status","GET",{},new AbortController().signal);
    expect(fake).toHaveBeenCalledTimes(1);
    const ctx=new Context();new SystemPrompt(ctx,{});new ToolRuntime(ctx,{mode:"native"});
    vi.stubEnv("WZ_FINANCE_HARNESS_TOKEN","synthetic-node-token");
    apply(ctx,{coreBaseURL:"http://127.0.0.1:18765"});
    expect(ctx.tools.schemas().map(schema=>schema.name)).toEqual(TOOL_NAMES);
    vi.unstubAllEnvs();
  });
  it.each(["http://localhost:8765","http://127.1:8765","http://2130706433:8765","http://[::1]:8765","https://127.0.0.1:8765","http://127.0.0.1:0","http://127.0.0.1:65536","http://127.0.0.1:08765","http://127.0.0.1:8765/","http://127.0.0.1:8765?x=1","http://127.0.0.1:8765#x","http://user@127.0.0.1:8765","http://127.0.0.1:8765\n"])("HC-009 rejects SSRF/config variant %s",coreBaseURL=>{
    expect(()=>new LoopbackFinanceClient({coreBaseURL,token:"synthetic-node-token"})).toThrow();
  });
  it.each([null, 18765, true])("HC-009 rejects non-string core configuration %s", value => {
    expect(()=>new LoopbackFinanceClient({coreBaseURL:value as never,token:"synthetic-node-token"})).toThrow();
  });
  it("HC-008 forwards controlled query/domain and validates extended closure outputs", async () => {
    const value = { topic: null, domain: "technical_guidance", query: "人工确认", status: "ok", candidates: [{
      policy_id: "FIN-DESIGN-1", title: "设计规格", status: "candidate", effective_date: null,
      summary: "人工确认", source_id: "FIN-DESIGN", source_title: "设计规格", version: "v1.1",
      source_status: "design_specification", source_date: "2026-08-21", source_digest: "a".repeat(64), section: "## 9",
    }] };
    const client = new LoopbackFinanceClient({ token: "synthetic-node-token", fetch: vi.fn(async input => {
      const url = new URL(String(input));
      expect(url.origin).toBe("http://127.0.0.1:8765");
      expect(url.searchParams.get("query")).toBe("人工确认");
      expect(url.searchParams.get("domain")).toBe("technical_guidance");
      expect(url.searchParams.has("topic")).toBe(false);
      return new Response(JSON.stringify(value));
    }) });
    const definitions = buildDefinitions(client);
    const policies = definitions[5]!;
    const result = await policies.execute({query:"人工确认",domain:"technical_guidance"}, {signal:new AbortController().signal} as never);
    expect(validateJsonSchemaValue(policies.output.schema, result)).toEqual([]);
    const summary={receipt_id:"00000000-0000-0000-0000-000000000001",state:"MANUAL_ONLY",row_version:1,
      candidate:{document_kind:null,expense_category_candidate:null,issue_date:null,currency:null,total_fen:null},validation_error_codes:[],
      has_candidate:false,ocr_excerpt:null,ocr_excerpt_status:"unavailable",evidence_references:[{kind:"receipt",receipt_id:"00000000-0000-0000-0000-000000000001"}]};
    expect(validateJsonSchemaValue(definitions[1]!.output.schema,summary)).toEqual([]);
    expect(validateJsonSchemaValue(definitions[6]!.output.schema,{total_fen:31,used_fen:11,reserved_fen:20,warning:false,hard_stopped:false,warning_threshold_fen:8000,hard_limit_fen:10000})).toEqual([]);
  });
  it("validates nullable draft outputs and discovers unknown dates without guessing a period", async () => {
    const draft = { receipt_id: "00000000-0000-0000-0000-000000000001", state: "REVIEW_REQUIRED", row_version: 3, document_kind: null, expense_category_candidate: null, period: null, currency: null, total_fen: null };
    const client = new LoopbackFinanceClient({
      token: "synthetic-node-token",
      fetch: vi.fn(async (input) => {
        const url = new URL(String(input));
        expect(url.origin).toBe("http://127.0.0.1:8765");
        expect(url.searchParams.has("period")).toBe(false);
        return new Response(JSON.stringify({ items: [draft], page: 1, page_size: 20, total: 1 }));
      }),
    });
    const definitions = buildDefinitions(client);
    const pending = definitions[0]!;
    const value = await pending.execute({ state: "REVIEW_REQUIRED", page: 1, page_size: 20 }, { signal: new AbortController().signal } as never);
    expect(validateJsonSchemaValue(pending.output.schema, value)).toEqual([]);
    const summary = definitions[1]!;
    const candidate = { document_kind: null, expense_category_candidate: null, issue_date: null, currency: null, total_fen: null };
    expect(validateJsonSchemaValue(summary.output.schema, { receipt_id: draft.receipt_id, state: draft.state, row_version: 3, candidate, validation_error_codes: [] })).toEqual([]);
    expect(validateJsonSchemaValue(summary.output.schema, { receipt_id: draft.receipt_id, state: draft.state, row_version: 3, candidate: { ...candidate, total_fen: 1.5 }, validation_error_codes: [] }).length).toBeGreaterThan(0);
  });
  it("exposes exactly seven tools", () => {
    expect([...TOOL_NAMES]).toEqual([
      "finance.list_pending_reviews",
      "finance.get_receipt_summary",
      "finance.propose_classification",
      "finance.explain_validation_errors",
      "finance.preview_monthly_package",
      "finance.search_policies",
      "finance.get_budget_status",
    ]);
  });

  it("registers exactly the finance whitelist in the real rc.7 registry path", () => {
    vi.stubEnv("WZ_FINANCE_HARNESS_TOKEN", "synthetic-node-token");
    const ctx = new Context();
    new SystemPrompt(ctx, {});
    new ToolRuntime(ctx, { mode: "native" });

    apply(ctx);

    expect(ctx.tools.schemas().map((schema) => schema.name)).toEqual(TOOL_NAMES);
    expect(ctx.tools.schemas().every((schema) => schema.name.startsWith("finance.")))
      .toBe(true);
    vi.unstubAllEnvs();
  });

  it("keeps every definition narrow, cooperative, and JSON-rendered", () => {
    const client = new LoopbackFinanceClient({
      token: "synthetic-node-token",
      fetch: vi.fn(),
    });
    const definitions = buildDefinitions(client);

    expect(definitions.map((definition) => definition.name)).toEqual(TOOL_NAMES);
    for (const definition of definitions) {
      expect(definition.timeoutMs).toBe(30_000);
      expect(definition.output.schema.type).toBe("object");
      expect(definition.output.schema.additionalProperties).toBe(false);
      expect(Object.keys(definition.parameters.properties ?? {})).not.toContain(
        "url",
      );
      const rendered = definition.output.render({}, { status: "synthetic" });
      expect(rendered).toEqual([
        { type: "text", text: '{"status":"synthetic"}' },
      ]);
    }
  });

  it("calls only the fixed loopback API with bearer auth and forwarded abort", async () => {
    const calls: Array<{ url: URL; init?: RequestInit }> = [];
    const fakeFetch = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
      calls.push({ url: new URL(String(input)), init });
      return new Response(JSON.stringify({ total_fen: 0 }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    });
    const client = new LoopbackFinanceClient({
      token: "synthetic-node-token",
      fetch: fakeFetch,
    });
    const controller = new AbortController();

    await client.request("/get_budget_status", "GET", {}, controller.signal);
    const pendingTool = buildDefinitions(client)[0];
    await pendingTool?.execute(
      {
        state: "REVIEW_REQUIRED",
        period: "2026-08",
        page: 1,
        page_size: 20,
        url: "https://example.invalid/not-forwarded",
      },
      { signal: controller.signal } as never,
    );

    expect(calls).toHaveLength(2);
    expect(calls[0]?.url.origin).toBe("http://127.0.0.1:8765");
    expect(calls[0]?.url.pathname).toBe("/api/v1/harness/get_budget_status");
    expect(calls[0]?.init?.signal).toBe(controller.signal);
    expect(new Headers(calls[0]?.init?.headers).get("authorization")).toBe(
      "Bearer synthetic-node-token",
    );
    expect(calls[1]?.url.pathname).toBe("/api/v1/harness/list_pending_reviews");
    expect(calls[1]?.url.searchParams.has("url")).toBe(false);
    expect(() => new LoopbackFinanceClient({
      baseUrl: "http://localhost:8765/api/v1/harness",
      token: "synthetic-node-token",
    })).toThrow("must remain loopback-only");
  });

  it("does not disclose the bearer token or response body on failure", async () => {
    const client = new LoopbackFinanceClient({
      token: "synthetic-node-token",
      fetch: vi.fn(async () => new Response("sensitive upstream body", { status: 503 })),
    });

    const failure = await client.request(
      "/get_budget_status",
      "GET",
      {},
      new AbortController().signal,
    ).catch((error: Error) => error.message);

    expect(failure).toBe("finance Harness request failed with status 503");
    expect(failure).not.toContain("synthetic-node-token");
    expect(failure).not.toContain("sensitive upstream body");
  });
});
