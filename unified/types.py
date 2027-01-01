"""JSON contracts consumed by the browser. Older profiles may omit any setting."""

from typing import Any, NotRequired, TypedDict


class ShadowsConfig(TypedDict, total=False):
    dynamic_shadows: bool
    soft_scenery_shadows: bool
    screen_space_reflections: bool
    ssr_surface_reflections: bool
    ssr_water_reflections: bool
    ssr_water_shader: bool
    water_wakes: bool
    water_effects: bool
    terrain_visuals: bool
    exe_shadow_patch: bool
    extend_shadow_detail: bool
    universal_atlas: bool
    atlas_scale: int
    sharp_scenery_shadows: bool
    sniper_shadow_focus: bool
    own_tank_sss: bool
    track_mud: bool
    track_blur: bool
    track_blur_strength: int
    fast_taa: bool
    taa_sharpness: int
    spread_bone_uploads: bool
    particle_optimization: bool
    wet_tank_shading: bool
    cpu_opt: bool
    pipeline_hash_opt: bool
    diagnostic_logs: bool


class Config(TypedDict, total=False):
    game_dir: str
    profile: str
    shadows: ShadowsConfig
    defaults: dict[str, int]
    tanks: list[dict[str, Any]]
    camo_textures: list[str]
    include_camos: bool
    mark_badges: bool
    compute_mode: str
    upscale_mode: str


class ApplyPlan(TypedDict):
    valid: bool
    total_actions: int
    summary: list[str]
    core_build: bool
    core_sync: bool
    data_cache_refresh: bool
    camos_error: str
    attachments_error: str
    replay_studio_error: str
    superseded_remove: list[str]
    cleanup_preserved: list[str]
    tanks_build: list[str]
    tanks_sync: list[str]
    tanks_remove: list[str]
    camos_build: bool
    camos_sync: bool
    camos_remove: bool
    native_apply: bool
    native_blocked_reason: str
    attachments_action: str
    replay_studio_action: str
    package_errors: list[str]


class Status(TypedDict):
    client: dict[str, Any]
    sync_state: str
    sync_plan: ApplyPlan
    core: dict[str, Any]
    tanks: list[dict[str, Any]]
    camos: dict[str, Any]
    attachments: dict[str, Any]
    replay_studio: dict[str, Any]
    native_shadow: dict[str, Any]
    shadow_features: dict[str, Any]
    client_patch: dict[str, Any]  # {"match": bool, "verified_version": str, "paused": [shadow option keys]}
    job_running: NotRequired[bool]
    job_revision: NotRequired[int]
