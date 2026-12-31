/** 只读候选指标。缺失代表未知，不能以热门配置或当前场面补历史。 */
export type RuleMetricName =
  | "actor_hp"
  | "opponent_hp"
  | "actor_energy"
  | "opponent_energy"
  | "debuff_layers"
  | "opponent_poison"
  | "opponent_freeze"
  | "opponent_cost_total"
  | "zero_cost_slots"
  | "unit_cost"
  | "opponent_unit_cost"
  | "opponent_power"
  | "missing_hp_steps_5"
  | "team_bug_others"
  | "team_bug_present"
  | "team_cute_layers"
  | "both_cute_layers"
  | "team_distinct_elements"
  | "team_bug_song_slots"
  | "opponent_buff_layers"
  | "field_buff_kinds"
  | "field_mark_kinds"
  | "team_has_cute"
  | "actor_buff_layers"
  | "team_response_count"
  | "team_status_count"
  | "team_defense_count"
  | "enemy_focus_switch_count"
  | "first_entry"
  | "first_action_since_entry"
  | "first_skill_in_battle"
  | "entry_actions"
  | "battle_charge_count"
  | "battle_focus_count"
  | "battle_response_count"
  | "battle_energy_spent"
  | "actor_energy_empty_at_end"
  | "opponent_is_hybrid"
  | "opponent_leader_bloodline"
  | "opponent_pollution_bloodline"
  | "opponent_off_type_bloodline"
  | "incoming_matches_carried"
  | "incoming_off_type"
  | "incoming_resisted"
  | "incoming_cost"
  | "incoming_attacker_energy"
  | "actor_hp_current"
  | "weekend"
  | "night"
  | "grass_environment"
  | "water_environment"
  | "previous_attack"
  | "swift"
  | "non_effect_attack"
  | "opponent_has_light_skill"
  | "slot_position"
  | "charge_trigger_count"
  | "self_poison_applications"
  | "self_freeze_applications"
  | "self_debuff_applications"
  | "life_recovered_percent"
  | "energy_stolen_count"
  | "own_water_uses"
  | "other_fire_uses_since_reset"
  | "other_elements_used"
  | "resisted_attacks_since_reset"
  | "slot_move_count"
  | "distinct_element_count"
  | "paired_choice_count"
  | "choice_uses_since_skill_use"
  | "actor_level"
  | "gained_levels"
  | "turn_match_count"
  | "turn_energy_spent"
  | "turn_focus_count"
  | "opponent_poison_after_damage"
  | "reaction_amount"
  | "first_action_turn"
  | "used_water_bullet"
  | "last_used_attack"
  | "team_earth_uses_before_entry"
  | "team_responses_before_entry"
  | "enemy_focus_before_first_entry"
  | "own_exit_count"
  | "own_first_action_count"
  | "own_other_element_uses"
  | "own_ice_distinct_since_reset"
  | "own_fire_distinct_since_reset"
  | "response_count_since_skill_use"
  | "energy_recovered_since_attack"
  | "previous_both_skill_cost_sum"
  | "incoming_target_responding"
  | "unrewarded_transmission"
  | "opponent_freeze_after_gain"
  | "direct_skill_defeat"
  | "burst_active"
  | "new_overheal_steps_5";

export interface RuleFactSnapshot {
  values: Array<{ metric: RuleMetricName; value: number }>;
}

export type RuleReactionKind =
  | "history_updated"
  | "opponent_replaced"
  | "damage_received"
  | "attack_received"
  | "energy_recovered"
  | "hp_recovered"
  | "ordinary_buff_gained"
  | "ordinary_debuff_gained"
  | "poison_damage"
  | "burn_damage"
  | "charge_started"
  | "response_success"
  | "defeated"
  | "opponent_defeated"
  | "slot_moved"
  | "own_debuff_dispelled"
  | "own_attack_finished"
  | "own_action_finished"
  | "action_finished";

/** 仅接受当前入场的确认结果。骰子及随机球不由系统代抽。 */
/** 技能伤害前的实际施加结果，added_layers 为 0 表示明确失败。 */
export interface RulePreDamageEffect {
  season: string;
  version: string;
  definition_digest: string;
  event_id: string;
  battle_id: string;
  action_id: string;
  use_index: number;
  turn: number;
  actor_id: string;
  target_id: string;
  slot_id: string;
  skill_id: string;
  effect_id: string;
  requested_layers: number;
  added_layers: number;
}

/** 同一精灵同一特性的整局进度，换下保留。 */
export interface RuleResponseProgress {
  battle_id: string;
  owner_id: string;
  trait_id: string;
  count: number;
  transformed: boolean;
}

export interface RuleTraitProfileFact {
  trait_id: string;
  owner_id: string;
  entry_event_id: string;
  value: string;
  active: boolean;
}

/** 实际结果事件，逐段伤害分别使用独立 event_id。 */
export interface RuleReactionFact {
  event_id: string;
  owner_id: string;
  kind: RuleReactionKind;
  subject: "actor" | "opponent";
  subject_id?: string | null;
  skill_id?: string | null;
  response_skill_id?: string | null;
  amount?: number | null;
  overheal?: number | null;
  overheal_before?: number | null;
  maximum_hp?: number | null;
}

/** 本段致命伤害的冻结输入，次数未知时不默认未触发。 */
export interface RuleLethalDamageFact {
  event_id: string;
  owner_id: string;
  source: "direct_skill" | "indirect" | "unknown";
  hp_before: number;
  damage: number;
  uses?: number | null;
  cute_capacity?: number | null;
  cute_added?: 0 | 1 | null;
  cute_source_event_id?: string | null;
  blood_guard_active?: boolean | null;
}

export type Side = "self" | "enemy";
export type BattlePhase = "preparation" | "battle" | "finished" | "archived";
export type DamageDisplayType = "single_damage" | "visual_total_damage" | "combo_repeated_damage" | "special_damage";

export interface TransmissionSlot {
  slot_id: string;
  skill_id: string;
  layers: number;
  locked: boolean;
}

export interface TransmissionSnapshot {
  slots: TransmissionSlot[];
  main_axis_slot_id?: string | null;
}

export interface TransmissionStepOut {
  layer: number;
  mask: string;
  before_slot_ids: string[];
  after_slot_ids: string[];
  remaining_layers: number[];
}

export interface TransmissionPreviewOut {
  initial: TransmissionSnapshot;
  final_slots: TransmissionSlot[];
  steps: TransmissionStepOut[];
  exhausted: boolean;
}

export interface StatBlock {
  hp: number | null;
  physical_attack: number | null;
  physical_defense: number | null;
  magic_attack: number | null;
  magic_defense: number | null;
  speed: number | null;
}

export interface ElfAbilityInfo {
  name?: string | null;
  description?: string | null;
}

export interface ElfDefinitionOut {
  ability?: ElfAbilityInfo | null;
  elf_id: string;
  elf_name: string;
  avatar: string;
  element_types_json: string;
  base_hp_talent: number;
  base_physical_attack_talent: number;
  base_physical_defense_talent: number;
  base_magic_attack_talent: number;
  base_magic_defense_talent: number;
  base_speed_talent: number;
  data_version?: string | null;
}

export interface ElfEvolutionStageOut {
  chain_id: string;
  elf_id: string;
  elf_name: string;
  avatar: string;
  element_types_json: string;
  stage_index: number;
  stage_name: string;
  form_name?: string | null;
  evolves_from_elf_id?: string | null;
  condition_json?: string | null;
  base_hp_talent: number;
  base_physical_attack_talent: number;
  base_physical_defense_talent: number;
  base_magic_attack_talent: number;
  base_magic_defense_talent: number;
  base_speed_talent: number;
}

export interface ElfEvolutionChainGroupOut {
  chain_id: string;
  chain_name?: string | null;
  source?: string | null;
  data_version?: string | null;
  stages: ElfEvolutionStageOut[];
}

export interface ElfEvolutionChainOut {
  current_elf_id: string;
  chains: ElfEvolutionChainGroupOut[];
  stages: ElfEvolutionStageOut[];
}

export interface RecognitionBoxOut {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export interface EnemyAvatarMatchedElfOut {
  elf_id: string;
  elf_name: string;
  avatar: string;
  element_types_json: string;
  data_version?: string | null;
  is_opening_eligible?: boolean;
  recognition_role?: "opening_candidate" | "runtime_form" | string;
  related_opening_elf_id?: string | null;
  relation_reason?: string | null;
}

export interface EnemyAvatarCandidateOut {
  dex_no: string;
  elf_name: string;
  file_name: string;
  icon_url: string;
  score: number;
  spatial_score: number;
  histogram_score: number;
  pixel_score: number;
  hash_score: number;
  edge_score: number;
  confidence_level: "high" | "medium" | "low" | string;
  matched_elves: EnemyAvatarMatchedElfOut[];
  related_forms?: EnemyAvatarMatchedElfOut[];
}

export interface EnemyAvatarSlotRecognitionOut {
  slot_index: number;
  box: RecognitionBoxOut;
  location_method: "black_slot" | "green_hp_bar" | "fixed_reference" | "custom_boxes" | string;
  location_confidence: number;
  candidates: EnemyAvatarCandidateOut[];
}

export interface EnemyAvatarSlotDebugOut {
  slot_index: number;
  crop_url: string;
  detail_url: string;
  top5_url: string;
}

export interface EnemyLineupRecognitionDebugOut {
  run_id: string;
  expires_after_seconds: number;
  annotated_image_url: string;
  contact_sheet_url: string;
  slots: EnemyAvatarSlotDebugOut[];
}

export interface EnemyLineupRecognitionOut {
  source_image_size: [number, number];
  icon_template_count: number;
  slots: EnemyAvatarSlotRecognitionOut[];
  warnings: string[];
  debug_artifacts?: EnemyLineupRecognitionDebugOut | null;
}

export interface CaptureAgentStatusOut {
  status_exists: boolean;
  status_path: string;
  schema_version?: string | null;
  checked_at_unix_ms?: number | null;
  graphics_capture_supported?: boolean | null;
  probe_status: "not_run" | "window_not_found" | "captured" | "capture_failed" | string;
  target_keyword?: string | null;
  window_found_count: number;
  selected_window?: Record<string, unknown> | null;
  capture?: Record<string, unknown> | null;
  preview_image_url?: string | null;
  message: string;
  raw_status: Record<string, unknown>;
}

export interface SkillDefinitionOut {
  skill_id: string;
  skill_name: string;
  skill_icon?: string | null;
  raw_description?: string | null;
  element_type: string;
  skill_category: string;
  base_power?: number | null;
  base_energy_cost: number;
  priority_modifier: number;
  damage_rule_json?: string | null;
  hit_rule_json?: string | null;
  effect_operations_json?: string | null;
}

export type SkillRuleReviewStatus =
  | "unreviewed"
  | "structured"
  | "partial"
  | "needs_review"
  | "ambiguous";

export interface SkillRuleReviewOut extends SkillDefinitionOut {
  review_status: SkillRuleReviewStatus | string;
  review_notes?: string | null;
  has_damage_rule: boolean;
  has_hit_rule: boolean;
  has_effect_operations: boolean;
  rule_source: string;
}

export interface SkillRuleCapabilityItem {
  key: string;
  label: string;
  implemented: boolean;
  tested: boolean;
  count: number;
  examples: string[];
  notes?: string | null;
}

export interface SkillRuleCapabilityAuditOut {
  total_skills: number;
  review_status_counts: Record<string, number>;
  executable_operation_counts: Record<string, number>;
  unsupported_operation_counts: Record<string, number>;
  future_hook_counts: Record<string, number>;
  supported_future_hook_counts: Record<string, number>;
  reserved_future_hook_counts: Record<string, number>;
  implemented_capabilities: SkillRuleCapabilityItem[];
  pending_capabilities: SkillRuleCapabilityItem[];
  risk_notes: string[];
}

export interface SkillRuleManualUpdate {
  damage_rule?: Record<string, unknown> | null;
  hit_rule?: Record<string, unknown> | null;
  effect_operations?: Record<string, unknown>[] | null;
  review_status?: SkillRuleReviewStatus;
  review_notes?: string | null;
}

export interface NatureDefinitionOut {
  nature_id: string;
  nature_name: string;
  positive_stat: string;
  positive_multiplier: number;
  negative_stat: string;
  negative_multiplier: number;
  neutral_multiplier: number;
}

export interface DamageCalculatorTalentInput {
  hp?: number;
  physical_attack?: number;
  physical_defense?: number;
  magic_attack?: number;
  magic_defense?: number;
  speed?: number;
}

export interface DamageCalculatorPanelInput {
  hp: number;
  physical_attack: number;
  physical_defense: number;
  magic_attack: number;
  magic_defense: number;
  speed: number;
}

export interface DamageCalculatorParticipantInput {
  guard_peak?: number | null;
  level?: number;
  elf_id: string;
  nature_id?: string | null;
  individual_talent_distribution?: DamageCalculatorTalentInput | null;
  panel_stats?: DamageCalculatorPanelInput | null;
}

export interface DamageCalculatorModifierInput {
  stat_layers?: { attack_up: number; attack_down: number; defense_up: number; defense_down: number } | null;
  weather_multiplier?: number | null;
  base_power_override?: number | null;
  power_multiplier?: number | null;
  flat_power_bonus?: number | null;
  stat_stage_multiplier?: number | null;
  stab_multiplier?: number | null;
  type_multiplier?: number | null;
  unstable_multiplier?: number | null;
  damage_reductions?: number[];
  hit_count?: number | null;
  charge_received_attack?: boolean | null;
  charge_received_attack_power?: number | null;
  defender_hp_percent?: number | null;
  condition_flags?: Record<string, boolean>;
  response_attack_success?: boolean | null;
  response_defense_success?: boolean | null;
  response_status_success?: boolean | null;
}

export interface DamageCalculatorCalculateInput {
  attacker: DamageCalculatorParticipantInput;
  defender: DamageCalculatorParticipantInput;
  skill_id: string;
  formula_type?: "attack" | "status" | "starfall";
  modifiers?: DamageCalculatorModifierInput;
  observed_damage_value?: number | null;
  notes?: string | null;
}

export interface DamageCalculatorParticipantOut {
  guard_peak?: number | null;
  level?: number;
  elf_id: string;
  elf_name?: string | null;
  element_types: string[];
  nature_id?: string | null;
  nature_name?: string | null;
  panel_stats: DamageCalculatorPanelInput;
  panel_source: string;
}

export interface DamageCalculatorBattleOptionOut {
  guard_peak?: number | null;
  level?: number;
  side: Side;
  elf_id: string;
  elf_name: string;
  avatar?: string | null;
  is_active_elf: boolean;
  current_hp_percent?: number | null;
  nature_id?: string | null;
  nature_name?: string | null;
  individual_talent_distribution?: DamageCalculatorTalentInput | null;
  panel_stats?: DamageCalculatorPanelInput | null;
  panel_source?: string | null;
  skill_ids: string[];
}

export interface DamageCalculatorLatestBattleOut {
  battle_id: string;
  battle_name?: string | null;
  phase: string;
  turn_number: number;
  self_active_elf_id?: string | null;
  enemy_active_elf_id?: string | null;
  self_lineup: DamageCalculatorBattleOptionOut[];
  enemy_lineup: DamageCalculatorBattleOptionOut[];
}

export interface DamageCalculatorBootstrapOut {
  latest_battle?: DamageCalculatorLatestBattleOut | null;
  type_effectiveness_rules: DamageCalculatorTypeEffectivenessOut[];
}

export interface DamageCalculatorTypeEffectivenessOut {
  attack_element_type: string;
  defense_element_type: string;
  multiplier: number;
}

export interface DamageCalculatorObservedComparisonOut {
  observed_damage_value: number;
  predicted_damage_value?: number | null;
  delta_value?: number | null;
  delta_percent_of_prediction?: number | null;
  inference_status: string;
  message: string;
}

export interface DamageStatLayer {
  stat: string;
  panel: number;
  sources: { name: string; value: string }[];
}

export interface DamageLayers {
  attack: DamageStatLayer;
  defense: DamageStatLayer;
  power: {
    sources?: { name: string; flat: string; multiplier: string }[];
    base: string;
    response: string;
    flat: string;
    skill: string;
    trait: string;
    effective: string;
    stab: string;
    type: string;
    weather: string;
    stage: string;
    stage_terms: [string, string] | null;
  } | null;
  settlement: {
    display_power: string;
    attacker_level?: number;
    defender_level?: number;
    level_vulnerability?: string;
    level_factor: string;
    extra: string;
    reductions: string[];
    reduction_product: string;
    raw_single: string;
    single: number;
    hits: number;
    total: number;
    rounding: "floor_per_hit";
  };
}

export interface DamageCalculatorResultOut {
  damage_layers?: DamageLayers | null;
  status: string;
  formula_type: string;
  attacker: DamageCalculatorParticipantOut;
  defender: DamageCalculatorParticipantOut;
  skill_id: string;
  skill_name?: string | null;
  damage_value?: number | null;
  damage_percent?: number | null;
  confidence: number;
  missing_parts: string[];
  unknown_factors: string[];
  explanation: Record<string, unknown>;
  multipliers: Record<string, unknown>;
  observed_comparison?: DamageCalculatorObservedComparisonOut | null;
  side_effect_policy: string;
}

export interface VoiceDamageCommandInput {
  transcript: string;
  auto_calculate?: boolean;
}

export interface VoiceEntityMatch {
  kind: "elf" | "skill" | "nature";
  text: string;
  entity_id: string;
  entity_name: string;
  confidence: number;
  source: "exact" | "alias" | "fuzzy" | "deepseek";
}

export interface VoiceDamageCommandOut {
  transcript: string;
  normalized_text: string;
  parse_mode: "local" | "deepseek";
  resolved_form?: DamageCalculatorCalculateInput | null;
  entity_matches: VoiceEntityMatch[];
  field_sources: Record<string, string>;
  defaults_applied: string[];
  warnings: string[];
  missing_fields: string[];
  calculation_result?: DamageCalculatorResultOut | null;
  metadata: Record<string, unknown>;
}

export interface StarfallComboCalculateInput {
  attacker: DamageCalculatorParticipantInput;
  defender: DamageCalculatorParticipantInput;
  trigger_skill_id: string;
  starfall_layers?: number;
  modifiers?: DamageCalculatorModifierInput;
  starfall_type_multiplier?: number | null;
  observed_damage_value?: number | null;
  notes?: string | null;
}

export interface StarfallComboResultOut {
  status: string;
  attacker: DamageCalculatorParticipantOut;
  defender: DamageCalculatorParticipantOut;
  trigger_skill_id: string;
  trigger_skill_name?: string | null;
  starfall_layers: number;
  skill_damage_value?: number | null;
  starfall_damage_value?: number | null;
  total_damage_value?: number | null;
  damage_percent?: number | null;
  remaining_hp?: number | null;
  is_kill?: boolean | null;
  confidence: number;
  missing_parts: string[];
  unknown_factors: string[];
  skill_result: DamageCalculatorResultOut;
  starfall_result: DamageCalculatorResultOut;
  observed_comparison?: DamageCalculatorObservedComparisonOut | null;
  side_effect_policy: string;
}



export interface DamageCalculatorInferDefenderInput {
  defender_level?: number;
  attacker: DamageCalculatorParticipantInput;
  defender_elf_id: string;
  skill_id: string;
  formula_type?: "attack";
  modifiers?: DamageCalculatorModifierInput;
  observed_damage_value: number;
  observed_hp_percent_before?: number | null;
  observed_hp_percent_after?: number | null;
  observed_hp_percent_delta?: number | null;
  top_n?: number;
  notes?: string | null;
}

export interface DamageCalculatorDefenderCandidateOut {
  rank: number;
  template_name?: string | null;
  nature_id: string;
  nature_name: string;
  individual_talent_distribution: DamageCalculatorTalentInput;
  relevant_defense_stat: string;
  hp_talent: number;
  defense_talent: number;
  panel_stats: DamageCalculatorPanelInput;
  predicted_damage_value?: number | null;
  predicted_damage_percent?: number | null;
  delta_value?: number | null;
  absolute_delta?: number | null;
  delta_damage_percent?: number | null;
  absolute_delta_damage_percent?: number | null;
  combined_error?: number | null;
  score: number;
  matched_within_tolerance: boolean;
  unknown_factors: string[];
  missing_parts: string[];
}

export interface DamageCalculatorInferDefenderOut {
  status: string;
  observed_damage_value?: number | null;
  observed_hp_percent_delta?: number | null;
  observed_hp_percent_before?: number | null;
  observed_hp_percent_after?: number | null;
  skill_id: string;
  skill_name?: string | null;
  searched_candidate_count: number;
  returned_candidate_count: number;
  candidates: DamageCalculatorDefenderCandidateOut[];
  assumptions: string[];
  side_effect_policy: string;
}

export interface DamageCalculatorInferAttackerInput {
  attacker_level?: number;
  attacker_guard_peak?: number | null;
  attacker_elf_id: string;
  defender: DamageCalculatorParticipantInput;
  skill_id: string;
  formula_type?: "attack";
  modifiers?: DamageCalculatorModifierInput;
  observed_damage_value: number;
  top_n?: number;
  notes?: string | null;
}

export interface DamageCalculatorAttackerCandidateOut {
  rank: number;
  template_name?: string | null;
  nature_id: string;
  nature_name: string;
  individual_talent_distribution: DamageCalculatorTalentInput;
  relevant_attack_stat: string;
  attack_talent: number;
  panel_stats: DamageCalculatorPanelInput;
  predicted_damage_value?: number | null;
  delta_value?: number | null;
  absolute_delta?: number | null;
  score: number;
  matched_within_tolerance: boolean;
  is_relevant_attack_positive_nature: boolean;
  has_relevant_attack_talent: boolean;
  unknown_factors: string[];
  missing_parts: string[];
}

export interface DamageCalculatorInferAttackerOut {
  status: string;
  observed_damage_value: number;
  skill_id: string;
  skill_name?: string | null;
  searched_candidate_count: number;
  returned_candidate_count: number;
  relevant_attack_stat: string;
  candidates: DamageCalculatorAttackerCandidateOut[];
  assumptions: string[];
  side_effect_policy: string;
}

export interface EffectDefinitionOut {
  effect_id: string;
  effect_name: string;
  icon?: string | null;
  category: string;
  polarity: string;
  display_group: string;
  display_priority: number;
  owner_scope: string;
  target_scope: string;
  attach_target_type: string;
  is_visible_icon: boolean;
  is_recognizable_by_icon: boolean;
  recognition_alias_json?: string | null;
  default_layers: number;
  max_layers?: number | null;
  stack_rule: string;
  refresh_rule?: string | null;
  duration_type: string;
  default_duration_turns?: number | null;
  default_duration_uses?: number | null;
  clear_on_switch: boolean;
  clear_by_abnormal_cleanse: boolean;
  clear_by_stat_clear: boolean;
  clear_by_mark_clear: boolean;
  clear_by_weather_replace: boolean;
  clear_by_skill_specific: boolean;
  can_be_transferred: boolean;
  can_be_converted: boolean;
  can_be_inherited: boolean;
  can_be_stolen: boolean;
  can_be_doubled: boolean;
  conflict_group?: string | null;
  conflict_policy?: string | null;
  formula_hooks_json?: string | null;
  stat_modifier_json?: string | null;
  damage_modifier_json?: string | null;
  skill_modifier_json?: string | null;
  action_modifier_json?: string | null;
  resource_modifier_json?: string | null;
  special_rule_id?: string | null;
  developer_notes?: string | null;
  data_version?: string | null;
}

export interface IndividualTalentInput {
  hp: number;
  physical_attack: number;
  physical_defense: number;
  magic_attack: number;
  magic_defense: number;
  speed: number;
}

export interface PlayerElfBuildCreate {
  level?: number;
  elf_id: string;
  nature_id: string;
  bloodline?: Bloodline | null;
  individual_talent_distribution: IndividualTalentInput;
  skill_ids: string[];
  build_name?: string | null;
  is_default?: boolean;
  notes?: string | null;
}

export interface PlayerElfBuildOut {
  level?: number;
  ability?: ElfAbilityInfo | null;
  build_id: string;
  build_name?: string | null;
  elf_id: string;
  bloodline: Bloodline;
  /**
   * 后端为配置列表和准备阶段下拉框冗余返回的中文精灵名。
   * 旧后端可能没有该字段，因此前端仍保留 elf_id 兜底。
   */
  elf_name?: string | null;
  avatar?: string | null;
  element_types_json?: string | null;
  nature_id: string;
  individual_talent_distribution_json: string;
  final_stats_json?: string | null;
  skill_ids: string[];
  is_default: boolean;
  notes?: string | null;
}

export interface EnemyDefaultConfigInput {
  preset?: string;
  nature_id: string;
  individual_talent_distribution: IndividualTalentInput;
}

export interface EnemyDefaultConfigOut {
  preset?: string;
  nature_id?: string;
  individual_talent_distribution?: IndividualTalentInput;
  recommended_personality?: string | null;
  recommended_personalities?: string[];
  recommended_bloodlines?: string[];
  recommended_skills?: RecommendedSkillOut[];
  recommended_talents?: RecommendedTalentOut[];
  recommendation_data_source?: string | null;
  [key: string]: unknown;
}

export interface RecommendedSkillOut {
  skill_id?: string | null;
  skill_name: string;
  skill_icon?: string | null;
  element_type?: string | null;
  skill_category?: string | null;
  rank?: number | null;
  percent?: number | null;
}

export interface RecommendedTalentOut {
  stat_key: string;
  value: number;
  rank?: number | null;
  percent?: number | null;
}

export interface EnemyPanelEstimateOut {
  estimate_id: string;
  battle_id: string;
  battle_elf_state_id: string;
  elf_id: string;
  default_config?: EnemyDefaultConfigOut | null;
  default_panel?: Record<string, unknown> | null;
  estimated_panel?: Record<string, unknown> | null;
  stat_constraints: Record<string, unknown>;
  confidence: Record<string, unknown>;
  unknown_factors: string[];
  confirmed_skill_ids: string[];
  evidence_summary: Record<string, unknown>[];
  updated_by_event_id?: string | null;
}

export interface EnemyPanelEstimateEvidenceOut {
  evidence_id: string;
  estimate_id: string;
  battle_id: string;
  source_event_id: string;
  observation_type: string;
  inferred_stats?: Record<string, unknown> | null;
  constraint_delta?: Record<string, unknown> | null;
  formula_context?: Record<string, unknown> | null;
  explanation?: Record<string, unknown> | null;
  unknown_factors: string[];
  conflict?: Record<string, unknown> | null;
  confidence?: string | null;
}

export type ResonanceMagic = "wish" | "heal" | "leader";
export const bloodlines = ["普通", "火", "水", "草", "冰", "电", "毒", "翼", "地", "虫", "龙",
  "幽灵", "武", "机械", "恶", "萌", "幻", "光", "首领", "污染"] as const;
export type Bloodline = typeof bloodlines[number];

export interface ResonanceInput {
  side: Side;
  elf_id: string;
  turn_number: number;
  magic: ResonanceMagic;
  bloodline?: Bloodline | null;
  form_id?: string;
  activate?: boolean;
}

export interface ResonanceState {
  magic: ResonanceMagic | null;
  remaining: number | null;
  bloodline?: Bloodline | null;
  forms?: { elf_id: string; name: string; first_skill?: string }[];
  ability?: string | null;
  ticks?: number;
  wish?: BattleSkillSlotDict;
  replacement?: { name: string; previous_skill_id: string | null };
}

export type TeamPresetSideUsage = "self" | "enemy" | "both";
export type TeamPresetSourceType = "custom" | "popular";

export interface TeamPresetSlotInput {
  bloodline?: Bloodline | null;
  slot_index: number;
  elf_id: string;
  build_id?: string | null;
  notes?: string | null;
}

export interface TeamPresetCreate {
  resonance?: ResonanceMagic | null;
  preset_name: string;
  side_usage?: TeamPresetSideUsage;
  source_type?: TeamPresetSourceType;
  notes?: string | null;
  slots: TeamPresetSlotInput[];
}

export interface TeamPresetSlotOut {
  build_retained?: boolean;
  build_bloodline?: Bloodline | null;
  bloodline?: Bloodline | null;
  slot_id: string;
  preset_id: string;
  slot_index: number;
  elf_id: string;
  elf_name?: string | null;
  avatar?: string | null;
  element_types_json?: string | null;
  build_id?: string | null;
  build_name?: string | null;
  notes?: string | null;
}

export interface TeamPresetOut {
  resonance?: ResonanceMagic | null;
  preset_id: string;
  preset_name: string;
  side_usage: TeamPresetSideUsage;
  source_type: TeamPresetSourceType;
  notes?: string | null;
  slots: TeamPresetSlotOut[];
  created_at?: string | null;
  updated_at?: string | null;
}

export interface BattleCreate {
  battle_name?: string | null;
  notes?: string | null;
}

export interface BattleOut {
  battle_id: string;
  battle_name?: string | null;
  phase: BattlePhase;
  turn_number: number;
  self_active_elf_id?: string | null;
  enemy_active_elf_id?: string | null;
  current_snapshot_id?: string | null;
  notes?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface AilmentPreview {
  loss_percent: number;
  gain_percent?: number;
  items: {
    effect_id: string;
    name: string;
    layers: number;
    loss_percent: number;
    gain_percent?: number;
    heal_percent?: number;
    clears_on_return?: boolean;
    threshold_percent?: number;
    reason?: string;
  }[];
}

export interface BattleElfStateDict {
  pending_level_gain?: number;
  level?: number;
  ability?: ElfAbilityInfo | null;
  ailment_preview?: AilmentPreview | null;
  leader_form_id?: string | null;
  bloodline?: Bloodline | null;
  state_id?: string;
  battle_id: string;
  side: Side;
  elf_id: string;
  elf_name?: string | null;
  avatar?: string | null;
  runtime_form_elf_id?: string | null;
  runtime_form_elf_name?: string | null;
  runtime_form_avatar?: string | null;
  runtime_form_reason?: string | null;
  effective_elf_id?: string | null;
  effective_elf_name?: string | null;
  effective_avatar?: string | null;
  individual_talent_distribution_json?: string | null;
  source_build_id?: string | null;
  effective_form_source?: "runtime_form" | "original" | string;
  panel_stats_json?: string | null;
  current_hp_value?: number | null;
  current_hp_percent?: number | null;
  energy?: number | null;
  skill_ids_json?: string | null;
  confirmed_skill_ids_json?: string | null;
  active_effect_instance_ids_json?: string | null;
  is_active_elf?: boolean;
  is_defeated?: boolean;
  last_switch_turn?: number | null;
  manual_override?: boolean;
  nature_id?: string | null;
  nature_name?: string | null;
  nature_source?: string | null;
  effective_panel_stats?: StatBlock | null;
  effective_panel_source?: string | null;
  [key: string]: unknown;
}

export interface BattleEffectInstanceDict {
  instance_id: string;
  battle_id: string;
  effect_id: string;
  category: string;
  owner_scope: string;
  owner_side?: Side | null;
  owner_elf_id?: string | null;
  owner_skill_slot_id?: string | null;
  field_id?: string | null;
  source_side?: Side | null;
  source_elf_id?: string | null;
  source_skill_id?: string | null;
  layers?: number;
  remaining_turns?: number | null;
  remaining_uses?: number | null;
  is_active?: boolean;
  applied_turn?: number | null;
  expire_turn?: number | null;
  last_updated_turn?: number | null;
  notes?: string | null;
  [key: string]: unknown;
}

export interface SkillPreviewInput {
  side: Side;
  elf_id: string;
  skill_id: string;
  power?: number | null;
}

export interface BattleSkillSlotDict {
  element_locked?: boolean;
  wish_attack?: boolean;
  wish_unavailable?: boolean;
  trait_hit_delta?: number;
  trait_power_percent?: number;
  trait_power_add?: number;
  slot_id: string;
  battle_id: string;
  side: Side;
  elf_id: string;
  slot_index: number;
  skill_id: string;
  current_energy_cost?: number | null;
  current_power?: number | null;
  cooldown_remaining?: number | null;
  active_effect_instance_ids_json?: string | null;
  manual_override?: boolean;
  slot_kind?: "carried" | "extra" | "confirmed_virtual" | "recommended_virtual" | "preview" | string;
  is_virtual?: boolean;
  recommendation_rank?: number | null;
  recommendation_percent?: number | null;
  recommendation_source?: string | null;
  skill_name?: string | null;
  skill_icon?: string | null;
  element_type?: string | null;
  skill_category?: string | null;
  static_base_power?: number | null;
  charge_preview?: {
    phase: "prepare" | "release" | "waiting" | "locked" | "bypass" | "cancel";
    count?: number | null;
    threshold?: number | null;
    hits?: number | null;
    pending_power?: boolean;
  };
  base_energy_cost?: number | null;
  effective_energy_cost?: number | null;
  /** 未提供表示不受奉献影响，null 表示尚未确认队伍奉献。 */
  dedication_bonus?: {
    power_add: number;
    hit_count_delta: number;
    energy_cost_delta: number;
    poison_layers: number;
    lifesteal_percent: number;
  } | null;
  trait_energy_cost_modifier?: {
    energy_cost_delta: number;
    items: Array<{
      source?: string | null;
      scope: string;
      energy_cost_delta: number;
    }>;
  };
  trait_fixed_hit_count?: {
    status: "not_applicable" | "resolved" | "conflict" | "unknown" | string;
    hit_count?: number | null;
    items: Array<{ source?: string | null; hit_count: number }>;
  };
  priority_modifier?: number | null;
  attacker_element_types?: string[];
  raw_description?: string | null;
  skill_description?: string | null;
  damage_rule_json?: string | null;
  hit_rule_json?: string | null;
  effect_operations_json?: string | null;
  skill_slot_effects?: BattleEffectInstanceDict[];
  power_preview?: {
    burst_inheritance?: BurstInheritance;
    status?: string;
    base_power?: number | null;
    static_base_power?: number | null;
    effective_display_power?: number | null;
    effective_display_power_text?: string | null;
    preview_scope?: string;
    multipliers?: Record<string, string>;
    flat_power_bonus?: string;
    details?: Record<string, unknown>;
    unknown_factors?: string[];
  };
  damage_preview?: SkillDamagePreview;
  [key: string]: unknown;
}

export interface SkillDamageTargetPreview {
  damage_by_use?: Array<{ use_index: number; damage: number; layers: DamageLayers }>;
  attack_options?: Array<{
    option_id: string;
    label: string;
    requires_response: boolean;
    damage: number;
    percent: number | null;
    layers: DamageLayers | null;
  }>;
  damage_layers?: DamageLayers | null;
  wish_response_layers?: DamageLayers | null;
  stat_modifiers?: {
    source?: string;
    effect_name?: string | null;
    role?: string;
    stat?: string;
    value?: string | number;
  }[];
  burst_inheritance?: BurstInheritance;
  wish_response_damage?: number;
  wish_response_percent?: number;
  status: string;
  side: Side;
  elf_id: string;
  elf_name?: string | null;
  is_active_target?: boolean;
  current_hp_percent?: number | null;
  damage_value?: number | null;
  damage_percent?: number | null;
  damage_percent_text?: string | null;
  confidence?: number | null;
  missing_parts?: string[];
  unknown_factors?: string[];
  attacker_panel_source?: string | null;
  defender_panel_source?: string | null;
  defender_max_hp?: number | null;
  single_damage?: number | null;
  hit_count?: number | null;
  hit_count_source?: string | null;
  total_damage?: number | null;
  single_use_total_damage?: number | null;
  effective_use_count?: number | null;
  effective_total_damage?: number | null;
  effective_total_damage_percent?: number | null;
  hit_rule?: Record<string, unknown> | null;
  multipliers?: Record<string, unknown>;
}

export interface SkillDamagePreview {
  status: string;
  preview_scope?: string;
  reason?: string;
  current_target?: SkillDamageTargetPreview | null;
  targets?: SkillDamageTargetPreview[];
}

export interface SpeedPreviewRow {
  label: string;
  source: string;
  enemy_base_speed: number;
  enemy_speed_modifier: number;
  enemy_current_speed: number;
  self_current_speed: number;
  delta: number;
  relation: "self_faster" | "enemy_faster" | "speed_tie" | string;
  is_close?: boolean;
  unknown_factors?: string[];
}

export interface SpeedPreviewTarget {
  side: Side;
  elf_id: string;
  elf_name?: string | null;
  effective_elf_id?: string | null;
  effective_elf_name?: string | null;
  is_active_target?: boolean;
  speed_modifier?: number;
  modifier_items?: Array<Record<string, unknown>>;
  unknown_factors?: string[];
  rows: SpeedPreviewRow[];
}

export interface BattleSpeedPreview {
  slower_first?: boolean;
  status: string;
  preview_scope?: string;
  notes?: string;
  self?: {
    side: Side;
    elf_id: string;
    elf_name?: string | null;
    effective_elf_id?: string | null;
    effective_elf_name?: string | null;
    panel_source?: string;
    base_speed?: number;
    speed_modifier?: number;
    current_speed?: number;
    modifier_items?: Array<Record<string, unknown>>;
    unknown_factors?: string[];
  };
  active_enemy?: SpeedPreviewTarget | null;
  enemy_team?: SpeedPreviewTarget[];
  assumptions?: Record<string, unknown>;
}

export interface StepChoiceInput {
  entry_id: string;
  skill_id: string;
  effect_key: string | null;
}

export interface ThreatConfirmationInput {
  side: Side;
  elf_id: string;
  entry_event_id: string;
  turn_number: number;
  lethal_threat: boolean;
  notes?: string | null;
}

export interface ThreatConfirmationState {
  elf_id: string;
  ability_name: string;
  entry_event_id: string | null;
  turn_number: number;
  can_confirm: boolean;
  reason: string | null;
  lethal_threat: boolean | null;
  confirmation_event_id: string | null;
  activated_this_entry: boolean;
  speed_bonus: number;
  dual_attack_bonus: number;
}

export interface BurstInheritance {
  status: "resolved" | "not_triggered" | "not_applicable";
  unique_effect_count: number;
  thunder_effect_keys?: string[];
  effects?: ReturnBonus["effects"];
  step?: {
    mode: "manual" | "all";
    entry_id: string;
    choice_event_id?: string | null;
    pending: boolean;
    effect_keys: string[];
  };
  power_add: number;
  use_count_delta: number;
  energy_cost_delta: number;
  opponent_cost?: number;
}

export interface ReturnBonus {
  elf_id: string;
  entry_id?: string;
  eligible_skill_ids?: string[];
  choice_event_ids?: Record<string, string>;
  next_use_count: number;
  inherit: "manual" | "all" | null;
  effects: Array<{
    effect_key: string;
    effect_name?: string | null;
    power_add?: number | string | null;
    use_count_delta?: number | null;
    energy_cost_delta?: number | null;
    opponent_cost?: number | null;
    label?: string;
  }>;
  choices: Record<string, string | null>;
}

export interface BattleStateOut {
  threat_confirmations?: Partial<Record<Side, ThreatConfirmationState>>;
  resonance?: Partial<Record<Side, ResonanceState>>;
  mana?: Record<Side, number>;
  return_bonuses?: Partial<Record<Side, ReturnBonus>>;
  battle: BattleOut;
  elves: BattleElfStateDict[];
  active_effects: BattleEffectInstanceDict[];
  skill_slots: BattleSkillSlotDict[];
  speed_preview?: BattleSpeedPreview | null;
  latest_snapshot_id?: string | null;
}

export interface LineupElfInput {
  source_preset_id?: string | null;
  bloodline?: Bloodline | null;
  side: Side;
  elf_id: string;
  build_id?: string | null;
  is_active_elf?: boolean;
}

export interface LineupInput {
  self_resonance?: ResonanceMagic | null;
  enemy_resonance?: ResonanceMagic | null;
  elves: LineupElfInput[];
}

export interface LineupOut {
  battle_id: string;
  created_elf_state_count: number;
  self_active_elf_id?: string | null;
  enemy_active_elf_id?: string | null;
}

export interface StartBattleInput {
  self_active_elf_id?: string | null;
  enemy_active_elf_id?: string | null;
}

export interface SwitchElfInput {
  side: Side;
  elf_id: string;
  turn_number?: number | null;
  notes?: string | null;
}

export interface SelfBuildChangeInput {
  scope?: "battle" | "global";
  build_id?: string;
  nature_id: string;
  individual_talent_distribution: IndividualTalentInput;
}

export interface RuntimeFormChangeInput {
  effective_elf_id?: string | null;
  hp_policy?: "keep_percent" | string;
  reason?: string | null;
  notes?: string | null;
}

export interface SkillSlotRuntimeUpdateInput {
  current_power?: number | null;
  current_energy_cost?: number | null;
  notes?: string | null;
}

export interface EndTurnInput {
  notes?: string | null;
}

export interface EndTurnResult {
  battle: BattleOut;
  battle_event: BattleEventOut;
  ended_turn_number: number;
  next_turn_number: number;
  snapshot_id: string;
  settlement_status: "not_implemented" | "settled" | "partial" | string;
  settlement_events: Record<string, unknown>[];
}

export interface DamageEventCreate {
  responded_skill_id?: string;
  responded_skill_energy_cost?: number;
  observed_energy_cost?: number | null;
  skill_use_index?: number | null;
  charge_received_attack?: boolean | null;
  charge_received_attack_power?: number | null;
  action_event_id?: string | null;
  new_action?: boolean;
  turn_number?: number | null;
  attacker_side?: Side | null;
  attacker_elf_id?: string | null;
  defender_side?: Side | null;
  defender_elf_id?: string | null;
  skill_id?: string | null;
  skill_confirmed?: boolean;
  skill_completion?: SkillCompletion | null;
  target_poison_immunity?: boolean | null;
  choices?: SkillChoiceSelectionInput[] | null;
  actor_energy_empty_at_turn_end?: boolean | null;
  hit_index?: number | null;
  hit_result?: HitResult | null;
  formula_type?: "attack" | "status" | string;
  effect_id?: string | null;
  effect_layers?: number | null;
  skill_element_type?: string | null;
  damage_reduced?: number | null;
  defense_skill_id?: string | null;
  response_attack_success?: boolean | null;
  response_defense_success?: boolean | null;
  response_status_success?: boolean | null;
  condition_flags?: Record<string, boolean> | null;
  damage_display_type: DamageDisplayType;
  damage_value?: number | null;
  final_total_damage_value?: number | null;
  per_hit_damage_value?: number | null;
  hit_count?: number | null;
  combo_count_source?: string | null;
  combo_confidence?: number | null;
  hp_percent_before?: number | null;
  hp_percent_after?: number | null;
  hp_value_before?: number | null;
  hp_value_after?: number | null;
  enemy_hp_percent_damage?: number | null;
  sync_observation?: boolean;
  damage_tolerance?: number;
  percent_tolerance?: number;
  notes?: string | null;
}

export interface DamageEventOut {
  event_id: string;
  battle_id: string;
  battle_event_id: string;
  attacker_side?: Side | null;
  attacker_elf_id?: string | null;
  defender_side?: Side | null;
  defender_elf_id?: string | null;
  skill_id?: string | null;
  damage_display_type: string;
  damage_value?: number | null;
  final_total_damage_value?: number | null;
  per_hit_damage_value?: number | null;
  hit_count?: number | null;
  computed_total_damage_value?: number | null;
  hp_percent_before?: number | null;
  hp_percent_after?: number | null;
  hp_percent_delta?: number | null;
  enemy_hp_percent_damage?: number | null;
  formula_context_json?: string | null;
  calculation_confidence?: number | null;
  manual_override: boolean;
}

export interface DamageEventCreateResult {
  battle_event: BattleEventOut;
  damage_event: DamageEventOut;
  snapshot_id: string;
  inference_result: Record<string, unknown>;
  post_settlement_events: Record<string, unknown>[];
}

export interface ResourceChangeEventCreate {
  turn_number?: number | null;
  resource_type: "hp" | "energy" | string;
  change_type: string;
  source_side?: Side | null;
  source_elf_id?: string | null;
  target_side?: Side | null;
  target_elf_id?: string | null;
  skill_id?: string | null;
  value_type: "value" | "percent" | string;
  value: number;
  before_value?: number | null;
  after_value?: number | null;
  confidence?: number | null;
  notes?: string | null;
}

export interface EffectApplyInput {
  effect_id: string;
  battle_id: string;
  owner_scope: string;
  owner_side?: Side | null;
  owner_elf_id?: string | null;
  owner_skill_slot_id?: string | null;
  field_id?: string | null;
  source_side?: Side | null;
  source_elf_id?: string | null;
  source_skill_id?: string | null;
  turn_number?: number | null;
  layers?: number | null;
  remaining_turns?: number | null;
  remaining_uses?: number | null;
  notes?: string | null;
  source?: "manual_input" | "auto_recognition";
}

export type DedicationKind = "power" | "hits" | "poison" | "energy" | "lifesteal";

export interface RandomDedicationAllocationInput {
  kind: DedicationKind;
  layers: number;
}

export interface RandomDedicationSubmitInput {
  side: Side;
  expected_layers: number;
  allocations: RandomDedicationAllocationInput[];
  source?: "manual" | "ocr";
  confirmed: boolean;
  notes?: string | null;
}

export interface DedicationCountOut {
  kind: DedicationKind;
  layers: number;
}

export interface DedicationSubmitOut {
  battle_id: string;
  side: Side;
  counts: DedicationCountOut[];
  source: "manual" | "ocr";
  latest_snapshot_id?: string | null;
  effect_instance_ids: string[];
}



export type ObservationType =
  | "damage_value"
  | "hp_percent_delta"
  | "speed_order"
  | "skill_seen"
  | "state_trigger"
  | "survival";

export interface PanelStatsInput {
  hp: number;
  physical_attack: number;
  physical_defense: number;
  magic_attack: number;
  magic_defense: number;
  speed: number;
}

export interface ObservationPayloadV1 {
  schema_version: "observation_payload_v1";
  context_kind: "damage" | "skill" | "speed" | "state" | "survival";
  roles?: {
    enemy_role?: "attacker" | "defender";
  };
  participants?: {
    attacker_side?: Side | null;
    attacker_elf_id?: string | null;
    defender_side?: Side | null;
    defender_elf_id?: string | null;
  };
  panels?: {
    attacker?: PanelStatsInput | null;
    defender?: PanelStatsInput | null;
    defender_max_hp?: number | null;
  };
  skill?: {
    skill_id?: string | null;
    defense_skill_id?: string | null;
    skill_category?: string | null;
    skill_element_type?: string | null;
    trigger_skill_id?: string | null;
    trigger_skill_element_type?: string | null;
    trigger_skill_category?: string | null;
  };
  response?: {
    attack_success?: boolean | null;
    defense_success?: boolean | null;
    status_success?: boolean | null;
  };
  formula?: Record<string, unknown>;
  effects?: Record<string, unknown>;
  observed?: Record<string, unknown>;
  matching?: Record<string, unknown>;
}

export interface ObservationCreate {
  enemy_elf_id: string;
  event_id?: string | null;
  observation_type: ObservationType;
  observed_value?: number | string | null;
  payload?: ObservationPayloadV1 | Record<string, unknown>;
  event_weight?: number | null;
}

export interface ObservationProcessResult {
  status: string;
  battle_id: string;
  enemy_elf_id: string;
  event_id: string;
  observation_type: string;
  estimate_id?: string | null;
  inferred_stat_count: number;
  affected_stats: string[];
  unknown_factor_count: number;
}

/** 技能事件 payload_json 中的入场事实。旧记录可能缺少这些字段。 */
export interface BattleEntryContext {
  entry_turn: number;
  entry_event_id?: string | null;
  entry_reason: "initial" | "switch" | "return" | "state_fallback";
  elapsed_turns: number;
}

export interface RuleBurstEffectFact {
  battle_id: string;
  side: Side;
  event_id: string;
  action_id: string;
  use_index: number;
  turn: number;
  actor_id: string;
  form_id: string;
  source_kind: "skill" | "trait";
  source_id: string;
  branch: string;
  definition_digest: string;
  field: "power" | "energy" | "use_count" | "opponent_energy_cost";
  value: number;
}

export interface RuleBurstHistory {
  season: string;
  version: string;
  battle_id: string;
  side: Side;
  action_id: string;
  use_index: number;
  turn: number;
  complete: boolean;
  effects: RuleBurstEffectFact[];
}

export interface RuleThreatAssessment {
  battle_id: string;
  owner_id: string;
  trait_id: string;
  entry_event_id: string;
  turn: number;
  lethal_threat?: boolean | null;
  activated_this_entry?: boolean | null;
}

export interface RuleGrantSource {
  battle_id: string;
  owner_id: string;
  form_id: string;
  side: Side;
  trait_id: string;
  entry_event_id: string;
  definition_digest: string;
  active: boolean;
}

export interface RuleBuffGain {
  event_id: string;
  target_id: string;
  effect_id: string;
  layers: number;
  category: "ordinary_buff" | "protected_buff" | "negative" | "mark";
  mirrored: boolean;
  remaining_turns?: number | null;
  remaining_uses?: number | null;
}

export interface RuleEntrySkillCopy {
  battle_id: string;
  actor_id: string;
  entry_event_id: string;
  empty_slot_ids: string[];
  slot_order: [string, string, string, string];
  opponent_id: string;
  last_event_id: string;
  last_skill_id: string;
  turn: number;
}

export interface LiveRulePlan {
  group: string;
  version: string;
  fingerprint: string;
  skill_id: string;
  choices: SkillChoiceSelectionInput[];
  operations: Array<Record<string, unknown>>;
  unknown: string[];
  power?: number | null;
  pending_attack_response?: Array<Record<string, unknown>>;
}

export interface SkillOperationResult {
  operation?: string;
  status?: string;
  reason?: string;
  grating_absorbed?: number;
  side?: Side;
  elf_id?: string;
  due_turn?: number;
  slot_id?: string;
  phase?: string;
  before?: unknown;
  after?: unknown;
  [key: string]: unknown;
}

export interface SkillEntryPayload {
  effect_operation_results?: SkillOperationResult[];
  post_damage_effect_operation_results?: SkillOperationResult[];
  live_rule_results?: Array<{
    operation: string;
    status: "executed" | "skipped" | "unknown";
    reason?: string | null;
    effect_id?: string;
    changes?: Array<Record<string, unknown>>;
    changed?: Array<Record<string, unknown>>;
  }>;
  completion_runtime?: { live_rule?: LiveRulePlan };
  entry_mana?: Record<Side, number>;
  return_plan?: {
    side: Side;
    elf_id: string;
    reason: string;
    repeat?: boolean;
    inherit?: "all" | "manual";
    next_use_count?: number;
  };
  trait_results?: Array<Record<string, unknown>>;
  leader_replacement?: {
    operation: "replace_first"; skill_id: string; slot_id: string; effect_name: string;
    previous?: { skill_id: string; slot_id: string; power?: number | null; cost?: number | null } | null;
    moved_slot_id?: string | null;
    original_lists?: { skill_ids_json: string[]; confirmed_skill_ids_json: string[] };
  };
  received_trait_results?: Array<Record<string, unknown>>;
  confirmed_defeat_growth?: Array<{
    status: string; slot_id: string; skill_id: string;
    field?: "current_power"; before?: number | null; after?: number;
    power_multiplier?: number; reason?: string;
  }>;
  interrupt_cooldown?: { side: Side; elf_id: string; skill_id: string; turns: number; available_turn: number };
  completed_use?: { element: string | null; count: number; resonance_spent?: number };
  mana_losses?: Array<{
    side: Side; elf_id: string; amount: number; hostile: boolean; direct: boolean;
    victim_trait?: string | null; attacker_trait?: string | null;
    base?: number; victim_modifier?: number; attacker_modifier?: number;
  }>;
  entry_damage_bonus?: {
    wish_category?: "physical" | "magic";
    actor_elements?: string[];
    actor_panel?: StatBlock;
    trait_power_add?: number; trait_unknown?: string[];
    attack_up: number; power_add: number; trait_hits?: number; trait_power_percent?: number;
  };
  entry_context?: BattleEntryContext;
  condition_flags?: Record<string, boolean>;
  burst_eligibility?: BattleEntryContext & {
    status: "eligible";
    reason: "entry_turn" | "continuous_burden";
    duration_turns: number;
    extended_by: string[];
  };
  skill_runtime?: {
    live_rule?: LiveRulePlan;
    free_use_count?: number;
    s6_uses?: Array<{
      use_index: number;
      hits: number;
      hit_delta: number;
      source: string;
      current_attack: { mode: string; value: number } | null;
      resonance: boolean;
      free?: boolean;
      conditions: Record<string, unknown>;
      unknown: string[];
    }>;
    s6_effects?: Array<{ name: string; use_index: number } & Record<string, unknown>>;
    return_use_count?: number;
    rule_input?: {
      response?: "attack" | "status" | "defense" | "failed" | null;
      opponent_effects?: Array<{ effect_id: string; layers: number }> | null;
      rule_facts?: RuleFactSnapshot | null;
      reaction?: RuleReactionFact | null;
      lethal_damage?: RuleLethalDamageFact | null;
      trait_profile?: RuleTraitProfileFact | null;
      pre_damage_effects?: RulePreDamageEffect[];
      response_progress?: RuleResponseProgress | null;
      burst_history?: RuleBurstHistory | null;
      threat_assessment?: RuleThreatAssessment | null;
      grant_sources?: RuleGrantSource[] | null;
      morphed_slots?: string[];
      buff_gain?: RuleBuffGain | null;
      entry_skill_copy?: RuleEntrySkillCopy | null;
      dispelled_actor_marks?: number | null;
      dispelled_opponent_marks?: number | null;
      conditions?: {
        entry?: BattleEntryContext;
        actor_hp_percent?: number | null;
        opponent_marks?: Array<{ effect_id: string; layers: number }> | null;
        entry_actions?: number | null;
        entry_skill_elements?: [string, string, string, string] | null;
        opponent_skill_elements?: [string, string, string, string] | null;
        actor_skill_costs?: [number, number, number, number] | null;
        defeated_allies?: number | null;
        opponent_skill_costs?: [number, number, number, number] | null;
        previous_elements?: string[] | null;
        skill_category?: "physical" | "magic" | "defense" | "status" | null;
        base_energy_cost?: number | null;
        turn_energy_spent?: number | null;
        turn_focus_count?: number | null;
        actor_entry_mana?: number | null;
        actor_cute_layers?: number | null;
        actor_elements?: string[] | null;
        skill_name?: string | null;
        unit_energy_cost?: number | null;
        opponent_entry_mana?: number | null;
        burst_active?: boolean;
        attack_skill?: boolean;
      };
      unavailable?: string;
    } | null;
  };
}

export interface BattleEventOut {
  event_id: string;
  battle_id: string;
  turn_number: number;
  action_order?: number | null;
  event_type: string;
  actor_side?: Side | null;
  actor_elf_id?: string | null;
  target_side?: Side | null;
  target_elf_id?: string | null;
  skill_id?: string | null;
  skill_confirmed: boolean;
  snapshot_id?: string | null;
  source: string;
  recognition_confidence?: number | null;
  manual_override: boolean;
  corrected_event_id?: string | null;
  is_voided: boolean;
  payload_json?: string | null;
  notes?: string | null;
}

export interface BattleEventCreate {
  turn_number: number;
  event_type: string;
  action_order?: number | null;
  actor_side?: Side | null;
  actor_elf_id?: string | null;
  target_side?: Side | null;
  target_elf_id?: string | null;
  skill_id?: string | null;
  skill_confirmed?: boolean;
  snapshot_id?: string | null;
  source?: string;
  recognition_confidence?: number | null;
  manual_override?: boolean;
  corrected_event_id?: string | null;
  is_voided?: boolean;
  payload_json?: string | null;
  notes?: string | null;
}

export interface SkillUseEventCreate {
  responded_skill_id?: string;
  responded_skill_energy_cost?: number | null;
  observed_energy_cost?: number | null;
  turn_number?: number | null;
  action_order?: number | null;
  actor_side?: Side | null;
  actor_elf_id?: string | null;
  target_side?: Side | null;
  target_elf_id?: string | null;
  skill_id: string;
  skill_confirmed?: boolean;
  skill_completion?: SkillCompletion | null;
  target_poison_immunity?: boolean | null;
  charge_received_attack?: boolean | null;
  charge_received_attack_power?: number | null;
  charge_release_outcome?: "success" | "interrupted" | "defeated" | null;
  actor_energy_empty_at_turn_end?: boolean | null;
  hit_index?: number | null;
  hit_result?: HitResult | null;
  hit_damage?: number | null;
  damage_reduced?: number | null;
  hit_count?: number | null;
  combo_count_source?: string | null;
  condition_flags?: Record<string, boolean> | null;
  manual_flags?: Record<string, boolean> | null;
  choices?: SkillChoiceSelectionInput[] | null;
  notes?: string | null;
}

export interface SkillChoiceSelectionInput {
  choice_id: string;
  option_id: string;
}

export interface SkillChoiceOptionOut {
  id: string;
  label: string;
  pending: string[];
}

export interface SkillChoiceOut {
  id: string;
  options: SkillChoiceOptionOut[];
}

export interface SkillChoicesOut {
  status: "available" | "none";
  skill_id: string;
  season: string;
  version: string;
  fingerprint: string;
  choices: SkillChoiceOut[];
}

export type SkillCompletion = "completed" | "interrupted" | "unknown";
export type HitResult = "connected" | "blocked" | "missed" | "unknown";

export interface BattleTimelineEventOut {
  event: BattleEventOut;
  detail_type?: string | null;
  detail: Record<string, unknown>;
}

export interface BattleTimelineTurnOut {
  turn_number: number;
  events: BattleTimelineEventOut[];
}


export interface BattleEventVoidInput {
  reason?: string | null;
  create_audit_event?: boolean;
}

export interface BattleEventCorrectInput {
  replacement_event: {
    turn_number: number;
    event_type: string;
    action_order?: number | null;
    actor_side?: Side | null;
    actor_elf_id?: string | null;
    target_side?: Side | null;
    target_elf_id?: string | null;
    skill_id?: string | null;
    skill_confirmed?: boolean;
    source?: string;
    recognition_confidence?: number | null;
    manual_override?: boolean;
    payload_json?: string | null;
    notes?: string | null;
  };
  reason?: string | null;
  void_original?: boolean;
}

export interface BattleReplayResult {
  battle_id: string;
  from_event_id: string;
  status: string;
  replay_scope?: string;
  rebuilt_estimate_count?: number;
  replayed_event_count?: number;
  replayed_observation_count?: number;
  skipped_event_count?: number;
  runtime_replay_status?: string;
  runtime_state_updated_count?: number;
  runtime_switch_event_count?: number;
  runtime_resource_event_count?: number;
  runtime_effect_change_event_count?: number;
  runtime_active_effect_count?: number;
  runtime_snapshot_id?: string | null;
  runtime_snapshot_rebuilt_count?: number;
  runtime_snapshot_effect_count?: number;
  runtime_damage_fallback_count?: number;
  runtime_skipped_event_count?: number;
  runtime_unsupported_event_types?: string[];
  message: string;
}

export interface BattleEffectSnapshotOut {
  snapshot_id: string;
  battle_id: string;
  turn_number: number;
  active_effect_instance_ids_json: string;
  self_active_elf_id?: string | null;
  enemy_active_elf_id?: string | null;
  self_elf_effect_ids_json?: string | null;
  enemy_elf_effect_ids_json?: string | null;
  self_side_effect_ids_json?: string | null;
  enemy_side_effect_ids_json?: string | null;
  field_effect_ids_json?: string | null;
  skill_slot_effect_ids_json?: string | null;
  turn_effect_ids_json?: string | null;
  full_snapshot_json?: string | null;
  source_event_id?: string | null;
}

export interface BattlePurgePlanOut {
  battle_id: string;
  battle_name?: string | null;
  phase?: string | null;
  can_purge: boolean;
  reason?: string | null;
  rows: Record<string, number>;
}

export interface BattlePurgeResultOut {
  dry_run: boolean;
  battle_count: number;
  battle_ids: string[];
  rows: Record<string, number>;
  message: string;
}


export interface RocomCheckRequest {
  /** 只检查前 N 条；0 表示全量。 */
  limit?: number;
  /** 响应中最多返回多少条新增精灵预览。 */
  include_new_elves_limit?: number;
}

export interface RocomCheckResponse {
  source: string;
  status: "changed" | "unchanged";
  checked_at: string;
  remote_count: number;
  local_rocom_count: number;
  new_elf_count: number;
  missing_local_count: number;
  new_elves: Array<Record<string, unknown>>;
  new_elves_truncated: boolean;
  remote_fingerprint: string;
  note: string;
}

export interface RocomDataUpdateRequest {
  /** 是否实际提交数据库事务；false 为 dry-run。 */
  commit?: boolean;
  /** 是否强制重新爬取已缓存精灵。 */
  force?: boolean;
  /** 只更新前 N 条；0 表示全量。 */
  limit?: number;
  /** 爬虫请求间隔下限秒数。 */
  delay?: number;
  /** 是否下载图片；MVP 默认仅记录远程图片 URL。 */
  with_images?: boolean;
  /** 可选规则数据版本号，例如 rocom_bwiki_20260516。 */
  data_version?: string | null;
  /** 是否写 raw/cleaned JSON 文件便于审阅。 */
  write_artifacts?: boolean;
  /** 是否按全量刷新 rocom 静态数据，重建 BWIKI 技能关系并软删除缺失静态项。 */
  refresh_static?: boolean;
  /** Update mode: incremental, full, or new_only. */
  update_mode?: "incremental" | "full" | "new_only";
}

export interface RocomLocalImportRequest {
  /** cleaned JSON 目录；留空时使用后端 ROCOM_DATA_DIR/cleaned。 */
  cleaned_dir?: string | null;
  /** 是否实际提交数据库事务；false 为 dry-run。 */
  commit?: boolean;
  /** 可选：覆盖 cleaned 数据中的 data_version。 */
  data_version?: string | null;
  /** 是否按全量刷新 rocom 静态数据，重建 BWIKI 技能关系并软删除缺失静态项。 */
  refresh_static?: boolean;
  /** Local import mode: incremental or full. */
  update_mode?: "incremental" | "full";
}

export interface ProjectBootstrapLocalRequest {
  /** cleaned JSON 目录；留空时使用后端 ROCOM_DATA_DIR/cleaned。 */
  cleaned_dir?: string | null;
  /** 是否实际提交数据库事务；false 为 dry-run。 */
  commit?: boolean;
  /** 可选：覆盖 cleaned 数据中的 data_version。 */
  data_version?: string | null;
}

export interface ProjectDataFileStatus {
  name: string;
  path: string;
  exists: boolean;
  size_bytes: number;
}

export interface ProjectRequiredDataItem {
  key: string;
  name: string;
  source: string;
  import_path: string;
  auto_on_startup: boolean;
}

export interface ProjectDataBootstrapStatus {
  ready: boolean;
  checked_at: string;
  counts: Record<string, number>;
  seed_rule_status?: Record<string, unknown>;
  missing_required: string[];
  local_cleaned_dir: string;
  local_package_ready: boolean;
  cleaned_files: ProjectDataFileStatus[];
  seed_files: ProjectDataFileStatus[];
  recommended_action: string;
  required_data: ProjectRequiredDataItem[];
}

export interface StaticSkillRuleSyncItem {
  skill_id: string;
  skill_name: string;
  review_status: string;
  review_notes?: string | null;
  changed_fields: string[];
  has_damage_rule: boolean;
  has_hit_rule: boolean;
  has_effect_operations: boolean;
}

export interface StaticEffectDefinitionSyncItem {
  effect_id: string;
  effect_name?: string | null;
  source_file?: string | null;
  changed_fields: string[];
  reason?: string | null;
}

export interface StaticEffectDefinitionSyncSummary {
  sources: string[];
  total_rows: number;
  up_to_date_count: number;
  pending_count: number;
  pending_items: StaticEffectDefinitionSyncItem[];
  pending_items_truncated: boolean;
  errors: string[];
}

export interface StaticSkillRuleSyncRequest {
  /** 是否实际提交数据库事务；false 为 dry-run。 */
  commit?: boolean;
  /** 只同步指定技能；留空表示同步全部待同步 structured 技能。 */
  skill_ids?: string[] | null;
  /** 可选技能名/ID 筛选；用于只同步当前筛选范围内的待同步规则。 */
  q?: string | null;
}

export interface StaticSkillRuleSyncResponse {
  source: string;
  query?: string | null;
  total_rows: number;
  status_counts: Record<string, number>;
  structured_total: number;
  up_to_date_count: number;
  skill_up_to_date_count?: number;
  effect_up_to_date_count?: number;
  pending_count: number;
  pending_skill_count?: number;
  pending_effect_count?: number;
  pending_items: StaticSkillRuleSyncItem[];
  pending_items_truncated: boolean;
  effect_definition_sync?: StaticEffectDefinitionSyncSummary | null;
  effect_pending_items?: StaticEffectDefinitionSyncItem[];
  missing_skills: Array<Record<string, unknown>>;
  errors: string[];
  applied_skill_ids: string[];
  applied_effect_ids?: string[];
  applied_count: number;
  applied_skill_count?: number;
  applied_effect_count?: number;
  transaction: string;
}

export interface EvolutionChainSyncRequest {
  commit?: boolean;
}

export interface EvolutionChainSyncResponse {
  source: string;
  chains_created: number;
  chains_updated: number;
  chains_refreshed: number;
  stages_created: number;
  stages_skipped_missing_elf: number;
  stages_skipped_duplicate_chain_elf: number;
  refresh_source: boolean;
  transaction: string;
}

export type PackageKind = "public" | "personal" | "auto";

export interface DataPackageInfo {
  package_id: string;
  kind: PackageKind;
  package_version: string;
  season_id: string;
  created_at: string;
  modules: string[];
  counts: Record<string, number>;
  size: number;
}

export interface ModuleVersion {
  module: string;
  package_id: string;
  package_version: string;
  season_id: string;
  created_at: string;
  installed_at: string;
  strategy: "merge" | "replace";
}

export interface ArchiveUsage {
  total_bytes: number;
  unmanaged_bytes: number;
  free_bytes: number;
  by_kind: Record<PackageKind, number>;
  auto_keep: number | null;
  protected_id: string | null;
}

export interface ArchiveCleanup {
  ids?: string[];
  keep?: number | null;
  save_policy?: boolean;
}

export interface PackageImportOptions {
  reset?: boolean;
  reset_confirmation?: string;
  season_mode?: "merge" | "replace";
  acknowledge_battles?: boolean;
  acknowledge_downgrade?: boolean;
  acknowledge_removal?: boolean;
}

export type StartupStatus = { status: "connecting" } | {
  status: "starting" | "ready" | "failed";
  stage: string;
  percent: number;
  copied_bytes: number;
  total_bytes: number;
  error: string | null;
  legacy_available?: boolean;
};

export type LegacyGroup = "database" | "rocom" | "packages" | "capture_agent";

export interface LegacyCleanupResult {
  directory: string;
  groups: { group: LegacyGroup; files: string[]; size: number; skipped: number; reason: string }[];
  preview_token: string | null;
  recycled: string | null;
}

export interface LocalStorageStatus {
  legacy_available?: boolean;
  database: string;
  assets: string;
  managed: boolean;
  can_open: boolean;
  database_bytes: number;
  asset_bytes: number;
  archive_bytes: number;
  backup_bytes: number;
  free_bytes: number;
  issues: string[];
}

export interface DataPackageStatus {
  storage: ArchiveUsage;
  versions: Record<string, ModuleVersion>;
  source_versions: Record<string, string>;
  modules: Record<string, string>;
  counts: Record<string, number>;
  schema: string;
  history: DataPackageInfo[];
}

export interface DataPackageExport {
  kind: "public" | "personal";
  modules?: string[];
  version?: string;
  season?: string;
}

export interface DataPackageResult {
  reset?: boolean;
  issues?: Record<string, string[]>;
  version_changes?: { module: string; before: ModuleVersion | null; after: ModuleVersion | null; older: boolean }[];
  details?: { module: string; name: string; field: string; before: string; after: string }[];
  active_battles?: { battle_id: string; battle_name: string | null; phase: string; turn_number: number }[];
  removed_presets?: { elf_id: string; elf_name: string }[];
  season_mode?: "merge" | "replace";
  cleanup_items?: DataPackageInfo[];
  cleanup_bytes?: number;
  cleanup_token?: string;
  cleaned?: number;
  keep?: number | null;
  save_policy?: boolean;
  package?: DataPackageInfo;
  diff?: Record<string, { added: number; updated: number; removed: number; unchanged: number }>;
  selected?: string[];
  changed?: boolean;
  committed?: boolean;
  preview_token?: string;
  backup_id?: string;
  image_count?: number;
  warnings: string[];
}

export interface RocomDataUpdateAccepted {
  job_id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  message: string;
}

export interface RocomJobProgress {
  stage?: string;
  message?: string;
  current?: number;
  total?: number;
  percent?: number;
  updated_at?: string;
  details?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface RocomDataUpdateJobStatus {
  job_id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  created_at: string;
  job_type: string;
  started_at?: string | null;
  finished_at?: string | null;
  params: Record<string, unknown>;
  result?: Record<string, unknown> | null;
  error?: string | null;
  progress?: RocomJobProgress;
}

export interface RuleVersion {
  season: string;
  version: string;
  fingerprint: string;
  skill_count: number;
  note: string | null;
}

export interface RulePreviewVersion {
  season: string;
  version: string;
  fingerprint: string;
}

export interface RuleParameter {
  branch: string | null;
  field: string;
  label: string;
  value: number;
  minimum: number;
  maximum: number;
}

export interface RuleAdjustment {
  skill_id: string;
  branch: string | null;
  field: string;
  before: number;
  after: number;
}

export interface RuleTuning {
  base_season: string;
  base_version: string;
  base_fingerprint: string;
  note: string;
  changes: RuleAdjustment[];
}

export interface RuleDraft extends RuleTuning {
  season: string;
  version: string;
}

export interface RuleSkillCatalog {
  tuning: RuleTuning | null;
  skills: {
    skill_id: string;
    name: string;
    description: string;
    pending: string[];
    parameters: RuleParameter[];
  }[];
}

export interface RuleTuningResult {
  fingerprint: string;
  differences: (RuleAdjustment & { name: string; label: string })[];
  preview_token: string | null;
  created: boolean;
  already_staged: boolean;
}
