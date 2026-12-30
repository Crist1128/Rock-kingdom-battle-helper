"""
己方精灵配置服务。

本服务负责创建、查询玩家提前录入的己方完整配置。准备阶段录入己方阵容时，
BattleService 会从这里读取确定的面板属性和技能槽，复制到 BattleElfState。
"""

from typing import get_args
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.calculation.levels import initial_level
from app.calculation.stat_calculator import (
    BaseTalentBlock,
    IndividualTalentDistribution,
    NatureRule,
    StatCalculator,
)
from app.core.element_aliases import ELEMENT_ALIASES, canonical_element_type
from app.core.enums import StatKey
from app.db.base import utc_now
from app.models.static import (
    ElfDefinition,
    NatureDefinition,
    PlayerElfBuild,
    PlayerElfBuildSkill,
    SkillDefinition,
)
from app.schemas.player_build import PlayerElfBuildCreate, PlayerElfBuildOut, PlayerElfBuildUpdate
from app.schemas.resonance import Bloodline
from app.utils.json import dumps_json, loads_json

_ELEMENT_BLOODLINES = {
    ELEMENT_ALIASES[line]: line for line in get_args(Bloodline) if line in ELEMENT_ALIASES
}


class PlayerElfBuildService:
    """
    己方配置业务服务。

    这里集中处理配置创建时的校验、面板属性计算和技能槽保存，避免 API 层直接
    操作多张表。
    """

    def __init__(self, db: Session) -> None:
        self.db = db

    def create_build(self, payload: PlayerElfBuildCreate) -> PlayerElfBuildOut:
        """
        创建己方精灵配置。

        创建时会：
        1. 校验精灵、性格和技能是否存在；
        2. 根据当前规则计算面板属性；
        3. 保存配置主体与技能槽；
        4. 如果 is_default=True，清除同精灵其他默认配置标记。
        """
        elf = self.db.get(ElfDefinition, payload.elf_id)
        if elf is None or elf.deleted_at is not None:
            raise ValueError(f"精灵不存在：{payload.elf_id}")

        nature = self.db.get(NatureDefinition, payload.nature_id)
        if nature is None or nature.deleted_at is not None:
            raise ValueError(f"性格不存在：{payload.nature_id}")

        self._validate_skill_ids(payload.skill_ids)

        individual = IndividualTalentDistribution(
            **payload.individual_talent_distribution.model_dump()
        )
        level = payload.level or initial_level(elf.ability)
        final_stats = StatCalculator.calculate_panel_stats(
            level=level,
            base=self._elf_to_base_talent_block(elf),
            individual=individual,
            nature=self._nature_to_rule(nature),
        )

        if payload.is_default:
            self._clear_default_builds(payload.elf_id)

        build = PlayerElfBuild(
            build_id=f"build_{uuid4().hex}",
            build_name=payload.build_name,
            elf_id=payload.elf_id,
            nature_id=payload.nature_id,
            level=level,
            bloodline=payload.bloodline or self.default_bloodline(elf),
            individual_talent_distribution_json=dumps_json(individual),
            final_stats_json=dumps_json(final_stats),
            is_default=payload.is_default,
            notes=payload.notes,
        )
        self.db.add(build)
        self.db.flush()

        for slot_index, skill_id in enumerate(payload.skill_ids):
            self.db.add(
                PlayerElfBuildSkill(
                    build_id=build.build_id,
                    slot_index=slot_index,
                    skill_id=skill_id,
                )
            )

        return self._save_and_read(build)

    def _save_and_read(self, build: PlayerElfBuild) -> PlayerElfBuildOut:
        """同一事务内确认配置和技能槽可读，避免提交后再次查询失败导致误报和重复保存。"""
        self.db.flush()
        output = self._to_out(build)
        self.db.commit()
        return output

    def update_build(self, build_id: str, payload: PlayerElfBuildUpdate) -> PlayerElfBuildOut:
        """
        更新己方精灵配置，并重新计算面板属性与技能槽顺序。

        设计说明：
        - 这里使用完整替换而不是局部更新，因为面板属性由 elf_id、nature_id、
          individual_talent_distribution 三者共同决定；只更新其中一项时也必须
          重新计算 final_stats_json。
        - skill_ids 的数组顺序就是技能槽位顺序。前端拖拽排序后只要提交新的
          skill_ids 即可，无需单独维护 slot_index。
        """
        build = self.db.get(PlayerElfBuild, build_id)
        if build is None or build.deleted_at is not None:
            raise LookupError(f"己方配置不存在：{build_id}")

        elf = self.db.get(ElfDefinition, payload.elf_id)
        if elf is None or elf.deleted_at is not None:
            raise ValueError(f"精灵不存在：{payload.elf_id}")

        nature = self.db.get(NatureDefinition, payload.nature_id)
        if nature is None or nature.deleted_at is not None:
            raise ValueError(f"性格不存在：{payload.nature_id}")

        self._validate_skill_ids(payload.skill_ids)

        individual = IndividualTalentDistribution(
            **payload.individual_talent_distribution.model_dump()
        )
        level = payload.level or (
            build.level if build.elf_id == elf.elf_id else initial_level(elf.ability)
        )
        final_stats = StatCalculator.calculate_panel_stats(
            level=level,
            base=self._elf_to_base_talent_block(elf),
            individual=individual,
            nature=self._nature_to_rule(nature),
        )

        if payload.is_default:
            self._clear_default_builds(payload.elf_id, exclude_build_id=build_id)

        build.elf_id = payload.elf_id
        build.nature_id = payload.nature_id
        build.level = level
        build.bloodline = payload.bloodline or self.default_bloodline(elf)
        build.build_name = payload.build_name
        build.individual_talent_distribution_json = dumps_json(individual)
        build.final_stats_json = dumps_json(final_stats)
        build.is_default = payload.is_default
        build.notes = payload.notes

        self._replace_skill_rows(build_id, payload.skill_ids)
        return self._save_and_read(build)


    def sync_training(
        self,
        build_id: str,
        elf_id: str,
        nature: NatureDefinition,
        individual: IndividualTalentDistribution,
    ) -> None:
        """仅同步培养和面板缓存，由调用方与战斗变更共同提交。"""
        build = self.db.get(PlayerElfBuild, build_id)
        if build is None or build.deleted_at is not None:
            raise LookupError("己方配置已删除或不存在，请刷新后重试")
        if build.elf_id != elf_id:
            raise ValueError("己方配置所属精灵已变化，请重新选择")
        elf = self.db.get(ElfDefinition, elf_id)
        if elf is None or elf.deleted_at is not None:
            raise ValueError("原始精灵不存在或已停用")
        # 全局配置按原始精灵计算，不能带入局内退化形态和临时技能。
        panel = StatCalculator.calculate_panel_stats(
            level=build.level,
            base=self._elf_to_base_talent_block(elf),
            individual=individual,
            nature=self._nature_to_rule(nature),
        )
        build.nature_id = nature.nature_id
        build.individual_talent_distribution_json = dumps_json(individual)
        build.final_stats_json = dumps_json(panel)

    def delete_build(self, build_id: str) -> None:
        """软删除己方配置。

        不物理删除配置主体，避免历史战斗中保存的 build_id 断链。普通列表
        接口会过滤 deleted_at，因此前端删除后不会再展示该配置。
        """
        build = self.db.get(PlayerElfBuild, build_id)
        if build is None or build.deleted_at is not None:
            raise LookupError(f"己方配置不存在：{build_id}")
        build.deleted_at = utc_now()
        self.db.commit()

    def get_build(self, build_id: str) -> PlayerElfBuildOut:
        """获取单个己方配置，并合并技能槽列表。"""
        build = self.db.get(PlayerElfBuild, build_id)
        if build is None or build.deleted_at is not None:
            raise LookupError(f"己方配置不存在：{build_id}")
        return self._to_out(build)

    def list_builds(self, elf_id: str | None = None) -> list[PlayerElfBuildOut]:
        """按精灵过滤或列出全部未删除配置。"""
        stmt = select(PlayerElfBuild).where(PlayerElfBuild.deleted_at.is_(None))
        if elf_id is not None:
            stmt = stmt.where(PlayerElfBuild.elf_id == elf_id)
        stmt = stmt.order_by(PlayerElfBuild.elf_id, PlayerElfBuild.build_name)
        return [self._to_out(item) for item in self.db.scalars(stmt).all()]

    def _replace_skill_rows(self, build_id: str, skill_ids: list[str]) -> None:
        """按 skill_ids 的顺序重建技能槽行。"""
        self.db.execute(delete(PlayerElfBuildSkill).where(PlayerElfBuildSkill.build_id == build_id))
        for slot_index, skill_id in enumerate(skill_ids):
            self.db.add(
                PlayerElfBuildSkill(
                    build_id=build_id,
                    slot_index=slot_index,
                    skill_id=skill_id,
                )
            )

    def _validate_skill_ids(self, skill_ids: list[str]) -> None:
        """校验技能 ID 是否都存在。"""
        if any(key.startswith("core_wish_") for key in skill_ids):
            raise ValueError("共鸣技能不能作为携带技能配置")
        if not skill_ids:
            return
        existing_ids = set(
            self.db.scalars(
                select(SkillDefinition.skill_id).where(SkillDefinition.skill_id.in_(skill_ids))
            ).all()
        )
        missing_ids = [skill_id for skill_id in skill_ids if skill_id not in existing_ids]
        if missing_ids:
            raise ValueError(f"技能不存在：{', '.join(missing_ids)}")

    def _clear_default_builds(self, elf_id: str, exclude_build_id: str | None = None) -> None:
        """同一精灵只保留一个默认配置，可排除当前正在更新的配置。"""
        stmt = select(PlayerElfBuild).where(
            PlayerElfBuild.elf_id == elf_id,
            PlayerElfBuild.deleted_at.is_(None),
            PlayerElfBuild.is_default.is_(True),
        )
        if exclude_build_id is not None:
            stmt = stmt.where(PlayerElfBuild.build_id != exclude_build_id)
        builds = self.db.scalars(stmt).all()
        for item in builds:
            item.is_default = False

    def current_panel_json(self, build: PlayerElfBuild, elf: ElfDefinition | None) -> str:
        """配置展示与新建对局共用，只读纠正旧公式缓存，不更新已开战面板。"""
        saved = build.final_stats_json or "{}"
        panel = loads_json(saved, {})
        iv = loads_json(build.individual_talent_distribution_json, {})
        if not elf or not isinstance(iv, dict) or not isinstance(panel, dict) or not panel:
            return saved
        nature = self.db.get(NatureDefinition, build.nature_id) if build.nature_id else None
        if nature is None or nature.deleted_at is not None:
            return saved
        try:
            base = self._elf_to_base_talent_block(elf)
            individual = IndividualTalentDistribution(**iv)
            rule = self._nature_to_rule(nature)
        except (ValueError, TypeError):
            return saved
        current = StatCalculator.calculate_panel_stats(base, individual, rule, build.level)
        if current.model_dump() != panel and StatCalculator.matches_legacy_panel(
            panel, base, individual, rule,
        ):
            return dumps_json({**panel, **current.model_dump()})
        return saved

    def _to_out(self, build: PlayerElfBuild) -> PlayerElfBuildOut:
        """将配置主体、精灵展示字段与技能槽合并为 API 输出结构。

        前端配置列表和准备阶段下拉框不能依赖一次性拉取全部精灵列表，因为
        全量规则库可能超过分页上限。这里直接把当前配置所属精灵的中文名、
        头像和系别冗余返回，既不改数据库，也能保证列表稳定显示中文信息。
        """
        skill_rows = self.db.scalars(
            select(PlayerElfBuildSkill)
            .where(PlayerElfBuildSkill.build_id == build.build_id)
            .order_by(PlayerElfBuildSkill.slot_index)
        ).all()
        elf = self.db.get(ElfDefinition, build.elf_id)
        return PlayerElfBuildOut(
            build_id=build.build_id,
            build_name=build.build_name,
            elf_id=build.elf_id,
            elf_name=elf.elf_name if elf is not None else None,
            ability=elf.ability if elf is not None else None,
            avatar=elf.avatar if elf is not None else None,
            element_types_json=elf.element_types_json if elf is not None else None,
            nature_id=build.nature_id,
            level=build.level,
            bloodline=build.bloodline or self.default_bloodline(elf),
            individual_talent_distribution_json=build.individual_talent_distribution_json,
            final_stats_json=self.current_panel_json(build, elf),
            skill_ids=[row.skill_id for row in skill_rows],
            is_default=build.is_default,
            notes=build.notes,
        )

    @staticmethod
    def _elf_to_base_talent_block(elf: ElfDefinition) -> BaseTalentBlock:
        """从精灵静态定义提取六维种族资质。"""
        return BaseTalentBlock(
            hp=elf.base_hp_talent,
            physical_attack=elf.base_physical_attack_talent,
            physical_defense=elf.base_physical_defense_talent,
            magic_attack=elf.base_magic_attack_talent,
            magic_defense=elf.base_magic_defense_talent,
            speed=elf.base_speed_talent,
        )

    @staticmethod
    def default_bloodline(elf: ElfDefinition | None) -> Bloodline:
        """按图鉴顺序取第一个可识别系别，排除首领、污染等特殊血脉。"""
        elements = loads_json(elf.element_types_json, []) if elf else []
        if isinstance(elements, list):
            for element in elements:
                if not isinstance(element, str):
                    continue
                key = canonical_element_type(element.lower())
                if key in _ELEMENT_BLOODLINES:
                    return _ELEMENT_BLOODLINES[key]
        return "普通"

    @staticmethod
    def _nature_to_rule(nature: NatureDefinition) -> NatureRule:
        """将数据库性格定义转换为计算器使用的 NatureRule。"""
        return NatureRule(
            nature_id=nature.nature_id,
            positive_stat=StatKey(nature.positive_stat),
            negative_stat=StatKey(nature.negative_stat),
        )

    def replace_build_skills(self, build_id: str, skill_ids: list[str]) -> PlayerElfBuildOut:
        """
        替换某个配置的技能槽。

        第一阶段主要用于手动纠错。后续可增加技能是否属于该精灵可学习技能池的
        严格校验。
        """
        build = self.db.get(PlayerElfBuild, build_id)
        if build is None or build.deleted_at is not None:
            raise LookupError(f"己方配置不存在：{build_id}")
        self._validate_skill_ids(skill_ids)
        self._replace_skill_rows(build_id, skill_ids)
        return self._save_and_read(build)
