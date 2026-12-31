"""S6 跨机制技能的审核依据，严格比对版本、原文和面板。"""

from app.core.config import settings
from app.models.static import SkillDefinition

# 技能编号、执行组、名称、类别、系别、单次费用、威力、完整原文。
_REVIEWED = {
    "rocom_skill_a56e08df6b": (
        "retreat", "风隐", "status", "wing", 2, None,
        "敌方和自己均脱离，先手-2。",
    ),
    "rocom_skill_90d9698ef6": (
        "situation", "占星术", "magic", "illusion", 0, None,
        "造成魔伤，本技能的能耗和威力会随机变化。",
    ),
    "rocom_skill_d760d29c0c": (
        "response", "截拳", "physical", "fighting", 3, 85,
        "造成物伤，应对状态：造成打断，回复被打断技能能耗的能量。",
    ),
    "rocom_skill_1377598619": (
        "condition_followup", "虫鸣", "magic", "bug", 2, 20,
        "造成魔伤，队伍中的精灵每携带1个虫鸣，本次技能连击数+1。",
    ),
    "rocom_skill_7804760157": (
        "growth", "糖酵解", "physical", "grass", 4, None,
        "造成物伤，自己每回复1点能量，本技能威力永久+15。",
    ),
    "rocom_skill_286966e3d4": (
        "situation", "下劈", "physical", "fighting", 3, 80,
        "造成物伤，本技能受到技能威力增益影响翻倍。",
    ),
    "rocom_skill_859cb8577a": (
        "response", "重金属粉尘", "status", "poison", 1, None,
        "携带的攻击技能获得附加中毒1，应对防御：改为获得附加中毒2。",
    ),
    "rocom_skill_f3debd5b71": (
        "situation", "万毒鸩羽", "magic", "poison", 4, 80,
        "不造成伤害，本技能每有10威力，敌方获得1层中毒，每有100威力，敌方获得1层中毒印记，该效果受敌方减伤影响。",
    ),
    "rocom_skill_2610ad87f2": (
        "response", "画地为牢", "status", "normal", 2, None,
        "敌方无法使用非本系技能，持续3回合。",
    ),
    "rocom_skill_74145ec890": (
        "response", "破防", "status", "fighting", 1, None,
        "敌方获得双防-80%，应对防御：额外使被应对技能冷却2回合。",
    ),
    "rocom_skill_bc463d2070": (
        "marks", "感光", "status", "light", 3, None,
        "自己获得7层光栅印记。",
    ),
    "rocom_skill_b0689cb845": (
        "situation", "怨灵", "physical", "ghost", 0, 120,
        "造成物伤，本技能能耗为敌方能量-3。",
    ),
    "rocom_skill_c8a9b1ed0d": (
        "situation", "复利", "physical", "dark", 3, 80,
        "造成物伤，若敌方有减益，本次技能威力+50。",
    ),
    "rocom_skill_36e4a2a68c": (
        "situation", "捕获叶", "magic", "grass", 3, 80,
        "造成魔伤，敌方每有1层寄生，本次技能威力+20%。",
    ),
    "rocom_skill_4bca70f812": (
        "situation", "龙之传承", "magic", "dragon", 3, 140,
        "蓄力，造成魔伤，若敌方本回合先手更换精灵，本次技能威力+200。",
    ),
    "rocom_skill_998c936377": (
        "condition_followup", "扫描", "magic", "light", 2, 75,
        "造成魔伤，共鸣：本次技能威力+50。",
    ),
    "rocom_skill_cf4a322a47": (
        "condition_followup", "高能脉冲", "magic", "light", 3, 40,
        "造成魔伤，2连击，共鸣：本次技能连击数+2。",
    ),
    "rocom_skill_012561d527": (
        "condition_followup", "自体传播", "status", "grass", 3, None,
        "行动时，自己的能量每比敌方高1点，敌方获得1层寄生。",
    ),
    "rocom_skill_6f84c08439": (
        "condition_followup", "墓地鬼火", "status", "ghost", 2, None,
        "自己获得魔攻+140%，行动时敌方每有1能量，获得的魔攻-10%。",
    ),
    "rocom_skill_04bfabc962": (
        "condition_followup", "合劲", "status", "fighting", 1, None,
        "自己获得物攻+80%，若上回合应对成功，额外回复6能量。",
    ),
    "rocom_skill_0e8662d28a": (
        "attack_response", "玫瑰斩", "physical", "fighting", 2, 65,
        "造成物伤，应对状态：额外再攻击1次。",
    ),
    "rocom_skill_685812a31e": (
        "attack_response", "绝情蛊", "magic", "poison", 3, 65,
        "造成魔伤，敌方获得1层中毒，应对状态：改为获得1层中毒印记。",
    ),
    "rocom_skill_ffa8f75f72": (
        "attack_response", "复燃", "magic", "fire", 2, 50,
        "造成魔伤，应对状态：本技能威力永久+50。",
    ),
    "rocom_skill_e55a3ac2ff": (
        "attack_response", "土壤液化", "physical", "earth", 3, 85,
        "造成物伤，应对状态：敌方获得3回合禁足。",
    ),
    "rocom_skill_40d1fb8baa": (
        "response", "暗箱操作", "status", "dark", 1, None,
        "自己获得双攻和双防-50%，应对防御：改为敌方获得双攻和双防-120%。",
    ),
    "rocom_skill_6c66b71a21": (
        "response", "跃跃欲试", "status", "cute", 1, None,
        "自己获得萌化：技能威力永久+10，应对防御：改为威力永久+40。",
    ),
    "rocom_skill_65ca29c243": (
        "response", "花香瘴", "status", "poison", 2, None,
        "敌方获得2层中毒，应对防御：改为获得2层中毒印记。",
    ),
    "rocom_skill_15c3387c86": (
        "response", "毛线团", "defense", "cute", 3, None,
        "减伤80%，应对攻击：自己获得萌化：双攻永久+50%。",
    ),
    "rocom_skill_d0ab8f190f": (
        "growth", "流星火雨", "physical", "fire", 3, 85,
        "造成物伤，每次击败敌方，本技能威力永久+85。",
    ),
    "rocom_skill_5937ae7c7b": (
        "growth", "蓄能轰击", "magic", "normal", 6, 120,
        "造成魔伤，每使用1次其他普通系技能，本技能能耗永久-2。",
    ),
    "rocom_skill_4ae2107a3c": (
        "growth", "全力撞击", "physical", "normal", 2, 65,
        "造成物伤，先手+1。每次使用后，本技能能耗永久+2。",
    ),
    "rocom_skill_cd3c1fb092": (
        "growth", "嗅迹", "magic", "bug", 5, 50,
        "造成魔伤，每次使用其他能耗小于等于1的技能后，威力永久+30。",
    ),
    "rocom_skill_42459b9e56": (
        "growth", "跳水", "magic", "water", 4, 90,
        "造成魔伤，每次使用其他水系技能后，本技能能耗永久-1。",
    ),
    "rocom_skill_06c17697e0": (
        "switch_reaction", "雪迷", "status", "ice", 1, None,
        "敌方获得2层冻结，若敌方本回合先手更换精灵，改为获得8层冻结。",
    ),
    "rocom_skill_126279cb2d": (
        "switch_reaction", "转圈圈", "magic", "cute", 3, 85,
        "造成魔伤，若敌方本回合先手更换精灵，本次攻击使敌方获得萌化。",
    ),
    "rocom_skill_4c6cb655c9": (
        "ailment", "破溃", "physical", "poison", 3, 85,
        "造成物伤，并触发1次敌方的中毒效果。",
    ),
    "rocom_skill_9d0945d5a6": (
        "ailment", "感应起电", "magic", "electric", 2, 75,
        "造成魔伤，迸发：敌方获得1层引电",
    ),
    "rocom_skill_4f4a7cba46": (
        "recovery", "灯笼果", "status", "grass", 1, None,
        "己方场下能量最少的精灵回复5能量。",
    ),
    "rocom_skill_3450842334": (
        "recovery", "蝙蝠", "physical", "dark", 2, 75,
        "造成物伤，并吸血50%。",
    ),
    "rocom_skill_ddff32e84d": (
        "recovery", "龙之突进", "physical", "dragon", 3, 95,
        "造成物伤，吸血50%，先手-1。",
    ),
    "rocom_skill_c6db4d008d": (
        "guard", "结网", "defense", "bug", 2, None,
        "减伤70%，应对攻击：下一次攻击时无视系别抵抗。",
    ),
    "rocom_skill_0cc97ab045": (
        "guard", "玻璃珠", "defense", "light", 3, None,
        "减伤70%，应对攻击：被应对技能变为透射，使用透射后变回原技能。",
    ),
    "rocom_skill_0157236450": (
        "guard", "力场护盾", "defense", "mechanical", 2, None,
        "减伤60%，应对攻击：下回合获得减伤60%，防御技能额外冷却1回合。",
    ),
    "rocom_skill_3300b90daa": (
        "attributes", "撒娇", "magic", "cute", 3, 30,
        "造成魔伤，3连击。自己获得萌化：全技能威力永久+10。",
    ),
    "rocom_skill_6ea4095de8": (
        "choice", "测不准原理", "status", "illusion", 2, None,
        "自己获得随机3层威力、连击数或能耗增益。",
    ),
    "rocom_skill_cf1867851a": (
        "choice", "薄纱环", "status", "illusion", 3, None,
        "选择：敌方随机获得1种负面印记或自己随机获得1种正面印记。",
    ),
    "rocom_skill_30cc844900": (
        "choice", "超声波", "status", "wing", 2, None,
        "自己获得全技能威力+20，选择：本次能耗-1或应对防御时改为全技能威力永久+20。",
    ),
    "rocom_skill_5cb4f1f406": (
        "dedication", "群飞", "status", "bug", 2, None,
        "使当前已有的奉献重新随机1次。",
    ),
    "rocom_skill_4ab02dc9cd": (
        "dedication", "迁飞扩散", "physical", "bug", 3, 55,
        "造成物伤，若敌方本回合先手更换精灵，己方队伍获得3次随机奉献。",
    ),
    "rocom_skill_4fd78840c4": (
        "ailment", "坏死", "status", "poison", 3, None,
        "敌方获得3层中毒，若敌方本回合先手更换精灵，入场的精灵会继承离场精灵的中毒层数。",
    ),
    "rocom_skill_c4c21ab694": (
        "ailment", "巴掌", "physical", "cute", 6, 110,
        "造成物伤，自己获得萌化：本次技能能耗-4。",
    ),
    "rocom_skill_5b3603bff5": (
        "attributes", "敬礼", "status", "fighting", 1, None,
        "自己获得物攻+80%，自己每成功应对1次，额外获得物攻+40%。",
    ),
    "rocom_skill_fc26b8e832": (
        "cleanse", "焚尽", "status", "fire", 1, None,
        "驱散自己所有印记，每驱散1层，获得物攻+30%。巧变：火系攻击技能。",
    ),
    "rocom_skill_66c494b7f8": (
        "cleanse", "焚毁", "magic", "fire", 2, 40,
        "造成魔伤，驱散敌方所有印记，每驱散1层，获得魔攻+20%。",
    ),
    "rocom_skill_bfb1381e88": (
        "situation", "追债", "magic", "dark", 3, 95,
        "造成魔伤，若敌方本回合回复过生命，本次技能威力变为3倍，先手-1。",
    ),
    "rocom_skill_491a6bd40d": (
        "situation", "草虫冲击", "physical", "bug", 3, 75,
        "造成物伤，若敌方本回合先手更换精灵，本次威力+90且无视敌方系别抵抗。",
    ),
}


def reviewed(skill: SkillDefinition | None) -> str | None:
    """只接管核对过的目录版本，关闭对应执行组时退回原路径。"""
    if not skill or skill.data_version != "nrc_s6_20261231":
        return None
    row = _REVIEWED.get(skill.skill_id)
    if row and row[0] in settings.battle_rule_groups and row[1:] == (
        skill.skill_name, skill.battle_category, skill.element_type, skill.base_energy_cost,
        skill.base_power, (skill.raw_description or "").strip(),
    ):
        return skill.skill_name
    return None
