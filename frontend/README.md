# Rock PVP Helper Frontend

这是洛克王国世界 PVP 战斗辅助工具的前端。当前前端已经切换到实时面板估计主流程，不再调用旧 `/api/v1/candidates/*` 接口。

## 技术栈

- React + TypeScript + Vite
- TanStack Query
- Zustand
- Tailwind CSS
- React Router、Vitest、Testing Library

## 启动方式

```bash
cd frontend
npm.cmd install --no-audit --no-fund
npm.cmd run dev
```

默认 API 地址通过 Vite 代理访问：

```text
VITE_API_BASE_URL=/api/v1
```

## 页面与接口

首次使用请在设置页导入公共 ZIP。日常流程为建立己方配置、准备阵容、进入详细工作台、查看事件和快照。独立计算器可直接使用。爬虫与 JSON 导入在「连接与管理 → 本机维护工具」。

- [前端进度](PROJECT_PROGRESS_UPDATE.md)记录功能与限制，[页面范围](FRONTEND_SCOPE.md)列出路由。
- 对照[接口文档](../docs/02_系统设计/前后端接口文档.md)、[客户端](src/lib/api.ts)和[类型](src/types/api.ts)核查请求。

## 验证

在 `frontend/` 执行 `npm.cmd test` 和 `npm.cmd run build`。生产构建包含 `npm.cmd run typecheck`。

## 边界

- 前端不实现伤害公式。
- 前端不计算速度概率。
- 前端不自行收窄敌方面板。
- 旧候选摘要、Top 候选、候选详情和候选 evidence 页面已经移除。
