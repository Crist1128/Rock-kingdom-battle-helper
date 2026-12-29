"""离线数据包管理接口。"""

from typing import Literal

from pydantic import BaseModel, Field


class PackageExport(BaseModel):
    kind: Literal["public", "personal"] = Field(
        default="public", description="可分发公共包或个人全库备份"
    )
    modules: list[str] | None = Field(default=None, description="公共模块列表，省略表示全部")
    version: str = Field(default="", max_length=80, description="包版本，留空按 UTC 生成")
    season: str = Field(default="", max_length=80, description="可选赛季标识")


class PackageInfo(BaseModel):
    package_id: str = Field(description="本地归档标识")
    kind: Literal["public", "personal", "auto"] = Field(description="公共包、个人备份或自动备份")
    package_version: str = Field(description="包版本")
    season_id: str = Field(description="赛季标签")
    created_at: str = Field(description="UTC 创建时间")
    modules: list[str] = Field(description="包含的模块")
    counts: dict[str, int] = Field(description="各类有效记录数")
    size: int = Field(description="压缩包字节数")


class ModuleVersion(BaseModel):
    module: str = Field(description="模块标识")
    package_id: str = Field(description="上次安装的公共包 ID")
    package_version: str = Field(description="上次安装的包版本")
    season_id: str = Field(description="包内赛季标签")
    created_at: str = Field(description="来源包制作时间")
    installed_at: str = Field(description="确认安装时间")
    strategy: str = Field(description="合并或完整替换")


class ArchiveUsage(BaseModel):
    total_bytes: int = Field(description="归档目录 ZIP 总字节数")
    unmanaged_bytes: int = Field(description="无法识别的归档占用")
    free_bytes: int = Field(description="磁盘可用字节")
    by_kind: dict[str, int] = Field(description="按包类型统计字节数")
    auto_keep: int | None = Field(description="自动备份保留数量，空表示无限制")
    protected_id: str | None = Field(description="不可删除的最新自动备份")


class CleanupRequest(BaseModel):
    ids: list[str] = Field(default_factory=list, description="手动清理的归档编号")
    keep: int | None = Field(None, ge=1, le=999, description="按数量保留最近的自动回滚点")
    save_policy: bool = Field(False, description="保存后续保留策略，keep 为空表示关闭")
    confirm: bool = Field(False, description="确认清理或保存策略")
    preview_token: str | None = Field(None, pattern="^[a-f0-9]{64}$", description="清理预览凭据")


LegacyGroup = Literal["database", "rocom", "packages", "capture_agent"]


class LegacyCleanupRequest(BaseModel, extra="forbid"):
    groups: list[LegacyGroup] = Field(default_factory=list, description="确认时选择的预览分组")
    confirm: bool = Field(False, strict=True, description="确认移入回收站，默认为仅预览")
    preview_token: str | None = Field(None, pattern="^[a-f0-9]{64}$", description="预览凭据")


class LegacyCleanupGroup(BaseModel):
    group: LegacyGroup = Field(description="固定分组，不接受任意文件路径")
    files: list[str] = Field(description="已核实的旧文件相对路径")
    size: int = Field(description="已核实文件的字节总数")
    skipped: int = Field(description="保留的不同、缺少副本或不安全的项目数")
    reason: str = Field("", description="无法清理的原因")


class LegacyCleanupResult(BaseModel):
    directory: str = Field(description="迁移来源目录")
    groups: list[LegacyCleanupGroup] = Field(description="预览或实际回收的分组")
    preview_token: str | None = Field(None, description="确认时必须携带，成功后失效")
    recycled: str | None = Field(None, description="移入 Windows 回收站的文件夹名")


class LocalStorageStatus(BaseModel):
    """只向本机提供实际存储路径和诊断结果。"""

    database: str = Field(description="当前数据库绝对路径")
    assets: str = Field(description="图鉴与识别资源目录")
    managed: bool = Field(description="是否使用 Windows 用户目录")
    can_open: bool = Field(description="是否支持打开本机文件夹")
    database_bytes: int = Field(description="数据库及 WAL 大小")
    asset_bytes: int = Field(description="资源目录大小")
    backup_bytes: int = Field(description="迁移及结构升级前的数据库备份大小")
    archive_bytes: int = Field(description="数据包归档目录大小")
    free_bytes: int = Field(description="数据库所在磁盘可用空间")
    issues: list[str] = Field(description="数据库健康和写入检查问题")
    legacy_available: bool = Field(False, description="有与当前项目匹配的迁移来源")


class PackageStatus(BaseModel):
    storage: ArchiveUsage = Field(description="本机空间管理")
    versions: dict[str, ModuleVersion] = Field(description="最近安装的公共模块")
    source_versions: dict[str, str] = Field(description="原有数据的来源版本")
    modules: dict[str, str] = Field(description="公共数据模块名称")
    counts: dict[str, int] = Field(description="当前有效数据量")
    schema_revision: str = Field(alias="schema", description="本机数据库迁移版本")
    history: list[PackageInfo] = Field(description="按创建时间倒序排列的本机归档")
