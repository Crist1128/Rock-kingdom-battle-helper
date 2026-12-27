"""
API v1 路由聚合模块。

按功能模块挂载接口，保持 URL 结构稳定，便于前端逐步接入。
"""

from fastapi import APIRouter

from app.api.v1.endpoints import (
    admin_battles,
    assets,
    battles,
    damage_calculator,
    data_packages,
    data_updates,
    effects,
    elves,
    estimates,
    health,
    natures,
    observations,
    player_builds,
    recognition,
    rule_preview,
    rule_tuning,
    skills,
    team_presets,
)

router = APIRouter()

router.include_router(health.router, tags=["health"])
router.include_router(elves.router, prefix="/elves", tags=["elves"])
router.include_router(skills.router, prefix="/skills", tags=["skills"])
router.include_router(natures.router, prefix="/natures", tags=["natures"])
router.include_router(effects.router, prefix="/effects", tags=["effects"])
router.include_router(player_builds.router, prefix="/player-builds", tags=["player-builds"])
router.include_router(team_presets.router, prefix="/team-presets", tags=["team-presets"])
router.include_router(battles.router, prefix="/battles", tags=["battles"])
router.include_router(
    damage_calculator.router,
    prefix="/damage-calculator",
    tags=["damage-calculator"],
)
router.include_router(estimates.router, prefix="/estimates", tags=["estimates"])
router.include_router(observations.router, prefix="/observations", tags=["observations"])
router.include_router(rule_preview.router, prefix="/rule-preview", tags=["rule-preview"])
router.include_router(assets.router, prefix="/assets", tags=["assets"])
router.include_router(recognition.router, prefix="/recognition", tags=["recognition"])
router.include_router(
    data_updates.router, prefix="/admin/data-updates", tags=["admin-data-updates"]
)
router.include_router(
    data_packages.router, prefix="/admin/data-packages", tags=["admin-data-packages"]
)
router.include_router(admin_battles.router, prefix="/admin/battles", tags=["admin-battles"])
router.include_router(rule_tuning.router, prefix="/admin/rule-tuning", tags=["admin-rule-tuning"])
