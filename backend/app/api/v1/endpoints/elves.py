"""
精灵管理端点模块。

提供精灵定义的查询接口，包括：
- 精灵列表查询（支持搜索和分页）
- 单个精灵详情查询
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.default_skills import DEFAULT_COMMON_SKILL_ID
from app.db.session import get_db
from app.models.static import ElfDefinition, ElfLearnableSkill, SkillDefinition
from app.schemas.static import ElfDefinitionOut, ElfEvolutionChainOut, SkillDefinitionOut
from app.services.evolution_chain_service import EvolutionChainService

# 创建路由实例
router = APIRouter()


@router.get("", response_model=list[ElfDefinitionOut])
def list_elves(
    q: str | None = Query(default=None, description="按 elf_name 模糊搜索"),
    limit: int = Query(default=50, ge=1, le=500, description="返回数量限制"),
    offset: int = Query(default=0, ge=0, description="偏移量"),
    db: Session = Depends(get_db),
) -> list[ElfDefinition]:
    """
    获取精灵列表。

    支持按名称模糊搜索，返回精灵定义列表。

    Args:
        q: 搜索关键词，匹配 elf_name 字段
        limit: 返回数量限制，默认 50，最大 500
        offset: 分页偏移量，默认 0
        db: 数据库会话，由依赖注入提供

    Returns:
        list[ElfDefinition]: 精灵定义列表，按名称排序

    Example:
        GET /api/v1/elves?q=火&limit=10
    """
    # 构建基础查询，排除已软删除的记录
    stmt = select(ElfDefinition).where(ElfDefinition.deleted_at.is_(None))

    # 如果有搜索关键词，添加模糊匹配条件
    if q:
        stmt = stmt.where(ElfDefinition.elf_name.contains(q))

    # 先按图鉴序号排序，方便列表、搜索和所有复用该接口的选择器保持一致。
    # 少数旧记录没有来源序号时放到末尾，再用名称和 ID 保证顺序稳定。
    stmt = stmt.order_by(
        ElfDefinition.source_pet_id.asc().nulls_last(),
        ElfDefinition.elf_name,
        ElfDefinition.elf_id,
    ).limit(limit).offset(offset)

    return list(db.scalars(stmt).all())


@router.get("/{elf_id}/skills", response_model=list[SkillDefinitionOut])
def list_elf_learnable_skills(
    elf_id: str,
    q: str | None = Query(default=None, description="按 skill_name 模糊搜索"),
    limit: int = Query(default=100, ge=1, le=500, description="返回数量限制"),
    offset: int = Query(default=0, ge=0, description="偏移量"),
    db: Session = Depends(get_db),
) -> list[SkillDefinition]:
    """查询某只精灵的可学习技能池。"""
    elf = db.get(ElfDefinition, elf_id)
    if elf is None or elf.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Elf not found")
    learnable_exists = (
        select(ElfLearnableSkill.id)
        .where(
            ElfLearnableSkill.elf_id == elf_id,
            ElfLearnableSkill.skill_id == SkillDefinition.skill_id,
        )
        .exists()
    )
    stmt = select(SkillDefinition).where(
        SkillDefinition.deleted_at.is_(None),
        or_(learnable_exists, SkillDefinition.skill_id == DEFAULT_COMMON_SKILL_ID),
    )
    if q:
        stmt = stmt.where(SkillDefinition.skill_name.contains(q))
    stmt = stmt.order_by(SkillDefinition.skill_name).limit(limit).offset(offset)
    return list(db.scalars(stmt).all())


@router.get("/{elf_id}/evolution-chain", response_model=ElfEvolutionChainOut)
def get_elf_evolution_chain(elf_id: str, db: Session = Depends(get_db)) -> ElfEvolutionChainOut:
    """查询某只精灵所在进化链，用于工作台运行时有效形态选择。"""
    result = EvolutionChainService(db).get_chain_for_elf(elf_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Elf not found")
    return result


@router.get("/{elf_id}", response_model=ElfDefinitionOut)
def get_elf(elf_id: str, db: Session = Depends(get_db)) -> ElfDefinition:
    """
    获取单个精灵详情。

    根据精灵 ID 获取完整的精灵定义信息。

    Args:
        elf_id: 精灵唯一标识符
        db: 数据库会话，由依赖注入提供

    Returns:
        ElfDefinition: 精灵定义详情

    Raises:
        HTTPException: 404 - 精灵不存在或已删除

    Example:
        GET /api/v1/elves/elf_001
    """
    # 查询精灵，使用 db.get 通过主键快速查找
    elf = db.get(ElfDefinition, elf_id)

    # 检查精灵是否存在且未被软删除
    if elf is None or elf.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Elf not found")

    return elf
