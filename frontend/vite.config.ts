import path from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), {
    name: "local-startup-status",
    // Python 导入依赖期间端口尚未监听。只为启动探测返回等待状态，其他代理错误照常报告。
    configureServer(server) {
      server.middlewares.use(async (req, res, next) => {
        if (req.method !== "GET" || req.url !== "/api/v1/startup") return next();
        res.setHeader("Cache-Control", "no-store");
        res.setHeader("Content-Type", "application/json; charset=utf-8");
        try {
          const response = await fetch("http://127.0.0.1:8001/api/v1/startup", {
            signal: AbortSignal.timeout(2500),
          });
          const body = await response.text();
          res.statusCode = response.status;
          res.end(body);
        } catch {
          res.end(JSON.stringify({ status: "connecting" }));
        }
      });
    },
  }],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8001",
        changeOrigin: true,
        xfwd: true,
      },
    },
  },
});
