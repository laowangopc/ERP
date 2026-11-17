# 多版式合成补充样本 v2

12件 / 17页，10个PDF原件、2个PNG原件。仅测试材料，非真实票据，不含真实公司、账号、发票章或付款记录，不可报销或付款。它补充而不替换S01-S30，不代表30张真实业务票据或OCR统计准确率已验收。

## 内容与独立性

- `generate.py`：独立手写的来源内容和版式，只读取字体及自身源码，不读取期望或Provider。
- `expectations.json`：另行维护的完整字段真值、模拟故障、人工类别补录与预期结局；不由生成器或被测代码反推。
- `generated/`：创建后只读的12件输入；原件SHA、页数和格式见 `manifest.json`。
- `transcripts/`：PDF为实际文本层提取；PNG为源绘制内容的人工脚本记录，明确不是OCR输出。
- `manifest.json`：绑定原件、文字记录、渲染PNG、字体和生成器hash，schema `finance-representative/v2`。
- `sample-book.pdf`：17页查看册，不作为单张票据摄取；同字节的最终查看入口在 `output/pdf/representative-v2-sample-book.pdf`。

清单SHA-256：`6f18b71dcfd45607d6947699110aa9a364ffd2117051e9ae9e3f954a81cca372`。
独立期望SHA-256：`549ac478d352a8dff5a68a63cb7c5d0a8fd7522d2df6c665e344cefd66d6f8d9`。
样本册SHA-256：`83558a3773cb0e1f3e4aea3839c8cf42ea0885d145d2df7f9bfa73f6d3284acd`。

## 覆盖

中文竖/横表格、窄幅图片、一分钱金额、大额金额、两页住宿、三页订单、缺日期/号码、金额冲突、倾斜图片、类别冲突、两页完整提示注入与第二页供应商失败。完整矩阵和编号测试见[测试方案](../../reports/stage0/REPRESENTATIVE-V2-TEST-CASES.md)。没有印章/二维码、真实拍照透视或全面市场版式覆盖。

测试专用Registry只接受清单绑定字节，并将可见中文标签转换为**脚本化合成响应**，通过现有真实扫描/渲染/worker/HTTP核心验证。它只在测试中显式注入；默认运行时仍不会自动识别这批新文件或任意票据。

正常6件经过HTTP模拟本人确认，异常6件保留待处理。月包时序必须如实区分：异常进入前可生成6件快照；后续已知同月异常进入后，新月包应被防遗漏校验阻止。旧快照仍可校验，不代表本月全部处理完成。

## 重建与保留

生成需要应用锁定环境的PyMuPDF/Pillow，以及独立作者环境的ReportLab 4.4.9、指定中文TTF字体。实际版本和字体hash在manifest中。不为作者工具修改应用锁文件；跨主机应安装同版本作者依赖或使用可用的捆绑运行时，重新验证字节一致性。

在app目录运行生成器，`--output-root` 必须是全新、已存在、为空的本地普通目录；`--font-path` 指定可用中文字体。`--authoring-library` 可选，仅用于补充作者环境库目录。不要指向本目录或任何已有材料目录。

```text
uv run --locked python ../fixtures/representative-v2/generate.py --output-root <new-empty-absolute-root> --font-path <absolute-cjk-ttf> --authoring-library <optional-authoring-site-packages>
```

两次独立输出目录的manifest和登记产物hash一致，才可称该作者环境下可重现。生成器拒绝非空根和覆盖既有文件。旧S01-S30、旧清单、失败测试根与早期样本一律保留；不自动清理或移动它们。
