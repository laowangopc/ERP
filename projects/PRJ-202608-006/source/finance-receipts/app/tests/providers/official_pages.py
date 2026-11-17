"""Sanitized captures of selected structures from official HTML responses.

Only reviewed headings, region sections, definition/specification blocks and
table cells are retained. Scripts, tracking, navigation and unrelated prose
from the raw responses are deliberately omitted. Raw-response digests below
are capture receipts; the omitted raw responses cannot be reproduced offline.
"""

QWEN_OFFICIAL_PAGES = (
    """
    <html><body>
      <nav>unrelated navigation: cn-beijing model pricing</nav>
      <h1>qwen3.5-ocr</h1>
      <table>
        <tr><th>能力项</th><th>支持情况</th><th>能力项</th><th>支持情况</th></tr>
        <tr><td>输入模态</td><td>Image</td><td>输出模态</td><td>Text</td></tr>
      </table>
      <table>
        <tr><th>参数</th><th>值</th><th>参数</th><th>值</th></tr>
        <tr><td>最大输入长度</td><td>49152</td><td>最大输出长度</td><td>16384</td></tr>
        <tr><td>上下文长度</td><td>65536</td><td></td><td></td></tr>
      </table>
      <h2>模型价格</h2>
      <section id="华北2-北京"><h4>华北<span> 2</span>（北京）</h4>
        <table>
          <tr><th>计费项</th><th>价格（元）</th><th>单位</th></tr>
          <tr><td>输入</td><td>0.5</td><td>每百万 tokens</td></tr>
          <tr><td>输出</td><td>2</td><td>每百万 tokens</td></tr>
        </table>
      </section>
    </body></html>
    """,
    """
    <html><body>
      <nav>unrelated navigation: qwen3.5-ocr cn-beijing 3072 8388608</nav>
      <h1>Qwen-OCR API参考</h1>
      <p>HTTP 调用配置的 endpoint ： POST https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions</p>
      <ul><li>华北 2（北京）地域：从 https://dashscope.aliyuncs.com 迁移至 https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com</li></ul>
      <p>其中 {WorkspaceId} 为您的业务空间 ID，可在阿里云百炼控制台的业务空间详情页面查看。现有域名仍可正常使用。</p>
      <table>
        <tr><td>请求体 model string （必选） 模型名称。 min_pixels 取值范围 qwen3.5-ocr 、 qwen-vl-ocr-latest 、 qwen-vl-ocr-2025-11-20 ：默认值和最小值均为 3072。 qwen-vl-ocr 、 qwen-vl-ocr-2025-08-28 及之前更新的模型：默认值和最小值均为 3136。 max_pixels 取值范围 qwen3.5-ocr、qwen-vl-ocr-latest、qwen-vl-ocr-2025-11-20 默认值：8388608 最大值：30720000。 qwen-vl-ocr、qwen-vl-ocr-2025-08-28 及之前更新的模型 默认值：6422528 最大值：23520000。 max_tokens integer qwen3.5-ocr ：默认值与最大值为 32768。 qwen-vl-ocr-latest 、 qwen-vl-ocr-2025-11-20 、 qwen-vl-ocr-2024-10-28 默认值与最大值均为模型的最大输出长度。 qwen-vl-ocr、qwen-vl-ocr-2025-04-13、qwen-vl-ocr-2025-08-28 默认值和最大值为 4096。</td></tr>
        <tr><td>chat 响应对象（非流式输出） message object 属性 content string 大模型的返回结果。 refusal string 该参数当前固定为 null。 tool_calls array 该参数当前固定为 null。 object string 始终为 chat.completion。 usage object 属性 completion_tokens integer prompt_tokens integer total_tokens integer。</td></tr>
      </table>
    </body></html>
    """,
)


DEEPSEEK_OFFICIAL_PAGES = (
    """
    <html><body><h1>模型 &amp; 价格</h1><table>
      <tr><th>模型</th><th>deepseek-v4-flash</th><th>deepseek-v4-pro</th><th>deepseek-v4-flash-vision-exp</th></tr>
      <tr><td>BASE URL (OpenAI 格式)</td><td colspan="3">https://api.deepseek.com</td></tr>
      <tr><td>思考模式</td><td colspan="3">支持非思考与思考模式（默认）</td></tr>
      <tr><td>上下文长度</td><td colspan="3">1M</td></tr>
      <tr><td>输出长度</td><td colspan="3">最大 384K</td></tr>
      <tr><td>功能</td><td>Json Output</td><td>支持</td><td>支持</td><td>支持</td></tr>
      <tr><td>价格 (1)(2)</td><td>百万tokens输入 （缓存命中）</td><td>空闲时段</td><td>0.05元</td><td>0.15元</td><td>0.05元</td></tr>
      <tr><td>高峰时段</td><td>0.10元</td><td>0.30元</td><td>0.10元</td></tr>
      <tr><td>百万tokens输入 （缓存未命中）</td><td>空闲时段</td><td>1.5元</td><td>4.5元</td><td>1.5元</td></tr>
      <tr><td>高峰时段</td><td>3.0元</td><td>9.0元</td><td>3.0元</td></tr>
      <tr><td>百万tokens输出</td><td>空闲时段</td><td>4.5元</td><td>13.5元</td><td>4.5元</td></tr>
      <tr><td>高峰时段</td><td>9.0元</td><td>27.0元</td><td>9.0元</td></tr>
    </table></body></html>
    """,
    """
    <html><body>
      <nav>unrelated prose: deepseek-v4-flash disabled json_object 384K</nav>
      <h1>Chat Completions API</h1>
      <pre>POST /chat/completions</pre>
      <section id="request-schema">
        <strong class="openapi-schema__property">model</strong><p>Possible values: [ deepseek-v4-flash , deepseek-v4-pro , deepseek-v4-flash-vision-exp ]</p>
        <p>thinking</p><p>Possible values: [ enabled , disabled ]</p><p>Default value: enabled</p>
        <p>max_tokens</p><p>integer nullable</p>
        <p>response_format</p><p>Possible values: [ text , json_object ]</p><p>Default value: text</p>
      </section>
      <section id="response-schema"><pre>{"id":"string","usage":{"completion_tokens":0,"prompt_tokens":0,"prompt_cache_hit_tokens":0,"prompt_cache_miss_tokens":0,"total_tokens":0}}</pre></section>
    </body></html>
    """,
    """
    <html><body><h1>JSON Output</h1>
      <pre>response = client.chat.completions.create(model="deepseek-v4-pro", response_format={"type":"json_object"}); json.loads(response.choices[0].message.content)</pre>
    </body></html>
    """,
    """
    <html><body><h1>思考模式</h1><table>
      <tr><th></th><th>控制参数（OpenAI 格式）</th><th>控制参数（Anthropic 格式）</th></tr>
      <tr><td>思考模式开关 (1)</td><td>{"thinking": {"type": "enabled/disabled"}}</td><td>{"reasoning": {"effort": "none/low/high/max"}} (none 表示关闭思考模式)</td></tr>
    </table><p>(1) 思考模式默认打开，且 effort 默认为 high</p></body></html>
    """,
)


EXTRACTION_NOTE = (
    "selected official heading, labeled request schema, region section, table and API-spec structures only"
)
EXTRACTION_VERSION = "official-record-v4"

SANITIZED_OFFICIAL_CAPTURES = QWEN_OFFICIAL_PAGES + DEEPSEEK_OFFICIAL_PAGES
EXPECTED_DERIVED_FRAGMENTS = (
    b'{"context_length":65536,"input_price_cny_per_million":"0.5","input_price_unit":"CNY per 1,000,000 tokens","kind":"qwen_model","max_input_tokens":49152,"max_output_tokens":16384,"model":"qwen3.5-ocr","output_price_cny_per_million":"2","output_price_unit":"CNY per 1,000,000 tokens","region":"cn-beijing","region_label":"\xe5\x8d\x8e\xe5\x8c\x97 2\xef\xbc\x88\xe5\x8c\x97\xe4\xba\xac\xef\xbc\x89"}',
    b'{"api_max_output_tokens":32768,"endpoint":"https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions","kind":"qwen_api","legacy_endpoint_available":true,"max_pixels":8388608,"min_pixels":3072,"refusal_null":true,"region":"cn-beijing","response_content_type":"string","response_object":"chat.completion","reviewed_models":["qwen3.5-ocr","qwen-vl-ocr-latest","qwen-vl-ocr-2025-11-20","qwen-vl-ocr","qwen-vl-ocr-2025-08-28","qwen-vl-ocr-2024-10-28","qwen-vl-ocr-2025-04-13"],"selected_model":"qwen3.5-ocr","tool_calls_null":true,"usage_fields":["completion_tokens","prompt_tokens","total_tokens"]}',
    b'{"base_url":"https://api.deepseek.com","cache_hit_input_offpeak":"0.05","cache_hit_input_peak":"0.10","cache_miss_input_offpeak":"1.5","cache_miss_input_peak":"3.0","context_length":"1M","kind":"deepseek_pricing","max_output_length":"384K","models":["deepseek-v4-flash","deepseek-v4-pro","deepseek-v4-flash-vision-exp"],"output_offpeak":"4.5","output_peak":"9.0","selected_model":"deepseek-v4-flash"}',
    b'{"kind":"deepseek_api","models":["deepseek-v4-flash","deepseek-v4-pro","deepseek-v4-flash-vision-exp"],"path":"/chat/completions","response_format_default":"text","response_formats":["text","json_object"],"thinking_default":"enabled","thinking_modes":["enabled","disabled"],"usage_fields":["completion_tokens","prompt_tokens","prompt_cache_hit_tokens","prompt_cache_miss_tokens","total_tokens"]}',
    b'{"kind":"deepseek_json","output_protocol":"JSON","response_format":"json_object"}',
    b'{"default":"enabled","kind":"deepseek_thinking","modes":["enabled","disabled"]}',
)

# capture_sha256 and fragment_sha256 values are filled from these exact retained
# bytes and independent expected fragments; raw_sha256 is only a receipt.
OFFICIAL_CAPTURE_METADATA = (
    ("https://help.aliyun.com/zh/model-studio/qwen3-5-ocr", "2026-08-25T21:28:21Z", "bcd264f4ca08c99ff5427cf9ea6ee09e5d742ea8b2f06f42f16a4541612cad6d", "53ced28c63f7681626d5d89b43ac8592137e34c865ed17ed89570c8e0142d86a", "f9d62fbb8c8f0147b8cb208dd74bda5967871f1b8fc713a62f4ca90c8daa404d", EXTRACTION_NOTE, EXTRACTION_VERSION),
    ("https://help.aliyun.com/zh/model-studio/qwen-vl-ocr-api-reference", "2026-08-25T21:28:21Z", "60f786457e9da6a80dd45a8d4c64f12b8d2ec17692598751f473760af38e5606", "7329111476039d1a974a23d23697188c5b390cd3f134e9ab2d062a0685536d59", "eaae638427019f4a5b1b66a1a2f2a8aa405fbc75041db339211d05b4d0193790", EXTRACTION_NOTE, EXTRACTION_VERSION),
    ("https://api-docs.deepseek.com/zh-cn/quick_start/pricing/", "2026-08-25T21:28:21Z", "593f092cc8e91ad568f4843a83264e2f7aa2551b5c46d1e35b5e2654e3f06a02", "18da1e00707370abea591d8bccf8de415fb37c7986a41d9232f8e6146f0d0996", "d1351c4d5da35e83dc6d0e2edbcfe652b8f8706fe6642e8100ecc558b996792c", EXTRACTION_NOTE, EXTRACTION_VERSION),
    ("https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/", "2026-08-25T21:28:21Z", "5bd6a3779a2eea27699d612d6bff8d68562b2a0ce21cb77fd0650ec5e0fbcfe4", "f04306639f0a010c54076d7d2bf76e0b44961f66eb3a18c2e96b4b4084f1cdf2", "46ce4a99f40c51e1550291999ab182e3920ed91597f25521482130039b750a28", EXTRACTION_NOTE, EXTRACTION_VERSION),
    ("https://api-docs.deepseek.com/zh-cn/guides/json_mode/", "2026-08-25T21:28:22Z", "364094d19e8a141c7ebb2d927baaf9a5961a89c66b9365e20ac96ad740d5aee4", "2ab79ed9841f4c6af4198a7d39187df2b21b974b48aa94a7f420300cf529d46f", "2484f1ada09c03cc443924060f7dc2b3e9e4fe7df3f351809d5f5745925e2a8a", EXTRACTION_NOTE, EXTRACTION_VERSION),
    ("https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/", "2026-08-25T21:28:22Z", "11edeebbfa499d1a586731a9fa246bc1341da81776d27358e9c4c71bc891fea1", "79e8fb4228a884e73321e83309a143d2f4d71fa7f50395e2d69d3566719f5919", "2bfe24337bff9d4d10ea9f2f90cd843969d91590c6f969bd576f64cb43563ac7", EXTRACTION_NOTE, EXTRACTION_VERSION),
)


def append_row(page: str, name: str, value: str) -> str:
    row = f"<tr><td>{name}</td><td>{value}</td></tr>"
    return page.replace("</table>", f"{row}</table>", 1)


def remove_row(page: str, marker: str) -> str:
    marker_index = page.index(marker)
    start = page.rindex("<tr", 0, marker_index)
    end = page.index("</tr>", marker_index) + len("</tr>")
    return page[:start] + page[end:]
