import { useEffect, useRef } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { FolderOpen, RefreshCw } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { LegacyCleanup } from "./LegacyCleanup";
import { ErrorBox, formatBytes, InfoMini } from "./shared";

export function StorageSettings({ token }: { token: string }) {
  const status = useQuery({
    queryKey: ["local-storage", Boolean(token)],
    queryFn: () => api.dataPackages.storage(token),
    retry: false, staleTime: 0, refetchOnWindowFocus: false,
  });
  const open = useMutation({ mutationFn: () => api.dataPackages.openStorage(token) });
  const data = status.data;
  const target = useRef<HTMLDivElement>(null);
  const loaded = !!data;
  useEffect(() => {
    if (loaded && window.location.hash === "#storage") target.current?.scrollIntoView?.({ block: "center" });
  }, [loaded]);
  return (
    <div ref={target} className="space-y-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        {data && !status.isError && <Badge variant={data.issues.length ? "warning" : "success"}>
          {data.issues.length ? "需要检查" : "数据库正常"}
        </Badge>}
        <Button variant="outline" size="sm" disabled={status.isFetching} onClick={() => status.refetch()}>
          <RefreshCw size={14} className={status.isFetching ? "animate-spin" : ""} />
          {status.isFetching ? "检查中…" : "重新检查"}
        </Button>
        {data?.can_open && <Button variant="outline" size="sm" disabled={open.isPending} onClick={() => open.mutate()}>
          <FolderOpen size={15} />打开数据文件夹
        </Button>}
      </div>
      {status.error && <ErrorBox text={status.error.message} />}
      {open.error && <ErrorBox text={open.error.message} />}
      {data && <>
        {data.issues.map(issue => <ErrorBox key={issue} text={issue} />)}
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-2 text-xs">
          <dt className="text-muted-foreground">{data.managed ? "用户数据库" : "数据库"}</dt>
          <dd className="select-all break-all font-mono">{data.database}</dd>
          <dt className="text-muted-foreground">图鉴与识别</dt>
          <dd className="select-all break-all font-mono">{data.assets}</dd>
        </dl>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
          <InfoMini label="数据库" value={formatBytes(data.database_bytes)} />
          <InfoMini label="图鉴与识别" value={formatBytes(data.asset_bytes)} />
          <InfoMini label="数据包与归档" value={formatBytes(data.archive_bytes)} />
          {data.managed && <InfoMini label="升级与修复备份" value={formatBytes(data.backup_bytes)} />}
          <InfoMini label="数据库磁盘可用" value={formatBytes(data.free_bytes)} />
        </div>
        <p className="text-xs leading-5 text-muted-foreground">
          {data.managed && "当前 Windows 账户共用此数据库。升级与修复前的数据库副本保存在 backups 文件夹。"}
          如需换机或恢复个人数据，请使用上方「离线数据包 → 个人备份与历史」。
        </p>
        {data.managed && data.legacy_available && !status.isError && (
          data.issues.length ? <p className="text-warning">请先解决数据库问题，再检查旧版数据。</p>
            : <LegacyCleanup key={token} token={token} refresh={() => void status.refetch()} />
        )}
      </>}
    </div>
  );
}
