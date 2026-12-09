from dataclasses import asdict, dataclass, field

PROTOCOL = 4
RULESET = "0.14"
TICKS = 60
ROUND_TICKS = 180 * TICKS
CELL_SIZE = 80
WALL_WIDTH = 6
COLORS = ("#e34849", "#2baa65", "#387de0", "#b678e1", "#1e2028")


@dataclass(frozen=True)
class TankRules:
    radius: float = 19
    muzzle_offset: float = 24
    forward_speed: float = 160
    reverse_speed: float = 160
    turn_speed: float = 4
    body_length: float = 36
    body_width: float = 30


@dataclass(frozen=True)
class BulletRules:
    radius: float = 2.5
    speed: float = 270
    life_ticks: int = 480
    max_bounces: int = 12
    magazine_size: int = 8
    regen_ticks: int = TICKS
    reload_ticks: int = 3 * TICKS


@dataclass(frozen=True)
class PowerupRules:
    cooldown_ticks: int = 12
    box_interval_ticks: int = 16 * TICKS
    box_interval_max_ticks: int = 20 * TICKS
    max_boxes: int = 1
    box_radius: float = 7
    box_life_ticks: int = 15 * TICKS
    spawn_clearance: float = CELL_SIZE
    weights: tuple = (("laser", 10), ("shield", 7), ("mine", 6), ("guided", 7))
    laser_max_bounces: int = 12
    shield_life_ticks: int = 8 * TICKS
    mine_charges: int = 3
    max_mines_per_tank: int = 3
    mine_arm_ticks: int = TICKS
    guided_speed: float = 180
    guided_turn_speed: float = 6.0
    guided_life_ticks: int = 6 * TICKS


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
