from dataclasses import asdict, dataclass, field

PROTOCOL = 2
RULESET = "0.7"
TICKS = 60
ROUND_TICKS = 180 * TICKS
CELL_SIZE = 80
WALL_WIDTH = 6
COLORS = ("#e34849", "#2baa65", "#387de0", "#b678e1")


@dataclass(frozen=True)
class TankRules:
    radius: float = 12
    muzzle_offset: float = 17
    forward_speed: float = 96
    reverse_speed: float = 72
    turn_speed: float = 3
    cooldown_ticks: int = 12


@dataclass(frozen=True)
class BulletRules:
    radius: float = 2.5
    speed: float = 200
    life_ticks: int = 600
    max_bounces: int = 12
    max_active_per_tank: int = 5
    magazine_size: int = 5
    reload_ticks: int = 3 * TICKS


@dataclass(frozen=True)
class PowerupRules:
    first_box_min_ticks: int = 45 * TICKS
    first_box_max_ticks: int = 60 * TICKS
    spawn_min_ticks: int = 50 * TICKS
    spawn_max_ticks: int = 65 * TICKS
    max_boxes: int = 1
    box_radius: float = 7
    box_life_ticks: int = 900
    spawn_clearance: float = CELL_SIZE
    weights: tuple = (("laser", 10), ("shield", 7), ("mine", 6), ("guided", 7))
    laser_max_bounces: int = 12
    shield_life_ticks: int = 8 * TICKS
    mine_charges: int = 3
    max_mines_per_tank: int = 3
    mine_arm_ticks: int = 60
    mine_life_ticks: int = 900
    mine_trigger_radius: float = 20
    mine_blast_radius: float = 32
    guided_life_ticks: int = 6 * TICKS


@dataclass(frozen=True)
class Rules:
    ticks_per_second: int = TICKS
    round_limit_ticks: int = ROUND_TICKS
    powerups_enabled: bool = False
    tank: TankRules = field(default_factory=TankRules)
    bullet: BulletRules = field(default_factory=BulletRules)
    powerups: PowerupRules = field(default_factory=PowerupRules)

    def public(self):
        return asdict(self)
