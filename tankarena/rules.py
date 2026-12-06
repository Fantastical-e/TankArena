from dataclasses import asdict, dataclass, field

PROTOCOL = 1
RULESET = "0.6"
TICKS = 60
DECISION_STEP = 3
ROUND_TICKS = 3600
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


@dataclass(frozen=True)
class PowerupRules:
    first_box_ticks: int = 120
    spawn_min_ticks: int = 480
    spawn_max_ticks: int = 720
    max_boxes: int = 2
    box_radius: float = 7
    box_life_ticks: int = 900
    spawn_clearance: float = CELL_SIZE
    spawn_path_cells: int = 3
    spawn_relaxed_path_cells: int = 2
    weights: tuple = (("laser", 10), ("frag", 7), ("mine", 6), ("homing", 7))
    laser_range: float = 6 * CELL_SIZE
    laser_max_bounces: int = 3
    laser_charge_ticks: int = 60
    frag_life_ticks: int = 90
    frag_rays: int = 12
    frag_range: float = 40
    mine_arm_ticks: int = 60
    mine_life_ticks: int = 900
    mine_trigger_radius: float = 20
    mine_blast_radius: float = 32
    homing_straight_ticks: int = 60
    homing_chase_ticks: int = 300


@dataclass(frozen=True)
class Rules:
    ticks_per_second: int = TICKS
    decision_step: int = DECISION_STEP
    round_limit_ticks: int = ROUND_TICKS
    powerups_enabled: bool = True
    tank: TankRules = field(default_factory=TankRules)
    bullet: BulletRules = field(default_factory=BulletRules)
    powerups: PowerupRules = field(default_factory=PowerupRules)

    def public(self):
        return asdict(self)
