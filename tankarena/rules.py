from dataclasses import asdict, dataclass, field

PROTOCOL = 4
RULESET = "0.16"
TICKS = 60
ROUND_TICKS = 180 * TICKS
CELL_SIZE = 80
WALL_WIDTH = 6
COLORS = ("#e34849", "#2baa65", "#387de0", "#b678e1", "#f28c28", "#1e2028")


@dataclass(frozen=True)
class TankRules:
    radius: float = 14
    muzzle_offset: float = 19
    forward_speed: float = 205
    reverse_speed: float = 205
    turn_speed: float = 6.2
    body_length: float = 27
    body_width: float = 22


@dataclass(frozen=True)
class BulletRules:
    radius: float = 2.0
    speed: float = 360
    life_ticks: int = 360
    max_bounces: int = 12
    magazine_size: int = 8
    regen_ticks: int = TICKS
    reload_ticks: int = 3 * TICKS


@dataclass(frozen=True)
class PowerupRules:
    cooldown_ticks: int = 7
    box_interval_ticks: int = 10 * TICKS
    box_interval_max_ticks: int = 14 * TICKS
    max_boxes: int = 1
    box_radius: float = 6
    box_life_ticks: int = 12 * TICKS
    spawn_clearance: float = CELL_SIZE
    weights: tuple = (("laser", 10), ("shield", 7), ("burst", 8), ("guided", 7))
    laser_max_bounces: int = 12
    shield_life_ticks: int = int(6.5 * TICKS)
    burst_radius: float = 4.0
    burst_speed: float = 290
    burst_life_ticks: int = 108
    burst_max_bounces: int = 8
    burst_frag_count: int = 16
    burst_frag_radius: float = 1.5
    burst_frag_speed: float = 460
    burst_frag_life_ticks: int = 45
    burst_frag_max_bounces: int = 3
    guided_speed: float = 240
    guided_turn_speed: float = 9.9
    guided_life_ticks: int = int(4.5 * TICKS)


@dataclass(frozen=True)
class Rules:
    ticks_per_second: int = TICKS
    round_limit_ticks: int = ROUND_TICKS
    finish_buffer_ticks: int = TICKS
    powerups_enabled: bool = False
    tank: TankRules = field(default_factory=TankRules)
    bullet: BulletRules = field(default_factory=BulletRules)
    powerups: PowerupRules = field(default_factory=PowerupRules)

    def public(self):
        return asdict(self)
