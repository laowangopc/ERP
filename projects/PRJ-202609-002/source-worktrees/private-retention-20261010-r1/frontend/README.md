# 前端（Vite + TypeScript + React）

新页面用 React 编写，构建产物是同源静态文件 `web/app/erp-react.{js,css}`，由 FastAPI 在 `/static/app/` 提供，满足工作台严格的 CSP（`script-src 'self'; style-src 'self'`：无内联脚本/样式）。

## 渐进替换方式

- `src/main.tsx` 登记由 React 渲染的页面（当前：`office-work` 工作台、`office-inventory` 库存查询、`office-business-documents` 业务办理的单据列表、`office-business-detail` 业务单据详情抽屉）。
- 可同时挂载多个页面（每个页面名一个根，例如列表 + 详情抽屉）；旧代码替换宿主内容时，下次挂载会自动释放失联的根。
- 详情抽屉：操作栏规则在 `detailActions()`（纯函数、有单元测试，与旧实现逐条一致），原件、关联单据、历史由 React 渲染；单据正文：采购链（需求、报价、订单、收货、退货、应付、付款）与销售链（客户、报价、订单及变更、预收及核销、交付、发票、退回、收款），见 `REACT_BODY_KINDS`，由 `DocumentBody` 渲染，其余种类仍用旧 `documentBody()` 生成的已转义 HTML；按种类的核对面板（预算预检、预付余额、实物流转等）仍由旧代码生成，经 `panelsHtml` 传入。
- 迁移一类正文前，先用同一批记录对新旧实现做文本与结构对比（`OfficeBusinessUI.documentBodyHtml` 提供旧实现输出），无差异再加入 `REACT_BODY_KINDS`。
- 也可只接管页面中的一块：业务办理页的业务域/子页签、经营核对、库存余额仍由 `office_business.js` 渲染，通用单据列表挂载到 `#business-body`，`mount(page, host, props)` 传入当前页签、接口路径、状态名称和筛选条件；筛选变化经 `onFilters` 回写旧模块，保存后重渲染时保留。
- 旧模块渲染前询问 `window.ErpReact.has(page)`；为真时调用 `mount(page, #content)`，离开页面时 `unmount()`。
- 导航、详情抽屉、权限、写操作仍走 `app.js` 既有流程：React 中带 `data-page`、`data-ow` 等属性的按钮由原有事件委托处理，因此可以一页一页迁移。
- 若构建产物缺失，旧模块自动回退为原生渲染。
- 旧模块的 `leave()` 调用 `unmount(page)`：只卸载自己挂载的页面（app.js 每次渲染都会调用其他页面的 leave）。
- 旧表单保存成功后派发 `document` 事件 `erp:changed`（`detail.page`），`usePagedList(…, page)` 据此刷新列表。

## 命令

```bash
npm ci
npm run build      # tsc 类型检查 + 构建到 ../web/app
npm test           # vitest（jsdom）组件测试
npm run lint:legacy  # 检查 web/*.js 是否引用了未定义的名字
npm run dev        # 监听源码并持续构建
```

Docker 镜像构建时会重新执行 `npm run build`。

## 约定

- 接口调用统一经 `src/lib/api.ts`：同源、自动带 CSRF、只向用户展示中文错误信息、401 回到登录页。
- 样式沿用 `web/shell.css` 的设计令牌和组件类名；React 专属样式写在 `src/styles.css`，不使用 `style` 内联字符串。
- 新页面需同时提供组件测试（`*.test.tsx`）。
