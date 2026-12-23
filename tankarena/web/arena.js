const boxIcons = {
  laser: {color:"#7ce8f2", label:"反弹激光", shape:new Path2D("M 1 -9 L -6 1 H -1 L -3 9 L 7 -2 H 2 L 5 -9 Z")},
  shield: {color:"#7cf2b2", label:"无敌护盾", shape:new Path2D("M 0 -8 L 7 -5 V 0 Q 7 5 0 9 Q -7 5 -7 0 V -5 Z")},
  burst: {color:"#ff944d", label:"爆裂弹", shape:new Path2D("M 0 -9 L 2.2 -3.2 L 8 -6 L 4 -1 L 9 1.5 L 3.4 2.6 L 6.5 8 L 1.2 4.5 L 0 9.5 L -1.2 4.5 L -6.5 8 L -3.4 2.6 L -9 1.5 L -4 -1 L -8 -6 L -2.2 -3.2 Z")},
  guided: {color:"#f1ade9", label:"手控弹", shape:new Path2D("M 0 -9 L 8 5 L 3 3 L 3 8 H -3 L -3 3 L -8 5 Z")},
};

const EPS = 1e-8;

function slab(origin, delta, lower, upper) {
  if (Math.abs(delta) <= EPS) return [-Infinity, Infinity];
  if (delta < 0) return [(upper - origin) / delta, (lower - origin) / delta];
  return [(lower - origin) / delta, (upper - origin) / delta];
}

function sweepCircle(x, y, dx, dy, cx, cy, radius) {
  const ox = x - cx, oy = y - cy;
  const c = ox * ox + oy * oy - radius * radius;
  const b = ox * dx + oy * dy;
  const a = dx * dx + dy * dy;
  if (c <= EPS) return (b < -EPS || c < -EPS || a <= EPS * EPS) ? 0 : null;
  if (a <= EPS * EPS || b >= 0) return null;
  // Match the referee's near-tangent fallback in tankarena_geometry.py.
  let disc = b * b - a * c;
  if (Math.abs(disc) <= 1e-12 * (b*b + a*(ox*ox + oy*oy + radius*radius))) {
    const cross = Math.abs(ox*dy - oy*dx);
    const limit = radius * Math.sqrt(a);
    const gap = limit - cross;
    const tol = 2e-15 * (limit + Math.abs(ox*dy) + Math.abs(oy*dx));
    if (gap < -tol) return null;
    disc = gap <= tol ? 0 : gap * (limit + cross);
  } else if (disc < 0) return null;
  const t = c / (-b + Math.sqrt(disc));
  return (t >= -EPS && t <= 1 + EPS) ? Math.max(0, Math.min(1, t)) : null;
}

const effectTicks = {
  bounce: 10, projectile_end: 18, laser: 18, burst_exploded: 24,
  pickup: 38, used: 24, shield_blocked: 30, eliminated: 32,
};
const maxEffectTicks = Math.max(...Object.values(effectTicks));

function upperBound(records, tick) {
  let lo = 0, hi = records.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    const entry = records[mid];
    if ((entry.frame?.tick ?? entry.tick) <= tick) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

// Indexed playback for both single replays and the two synchronized lab views.
export function createReplayTrack(canvas, replay, focus = null) {
  const {arena, frames, colors, teams, tank, roster, ticks} = replay;
  const names = roster.map(row => row.name);
  const board = createArena(canvas, {arena, frame: frames[0].frame, colors, teams, tank, names, focus});
  const effects = [];
  for (const item of frames) {
    for (const event of item.events || []) {
      if (event.kind in effectTicks) effects.push(event);
    }
  }
  effects.sort((a, b) => a.tick - b.tick);
  let lastTick = null, current = null;
  return {
    eventsBetween(from, to) {
      return effects.slice(upperBound(effects, from), upperBound(effects, to));
    },
    draw(time) {
      const tick = Math.max(0, Math.min(time, ticks));
      if (tick === lastTick) return current;
      const i = Math.max(0, upperBound(frames, tick) - 1);
      current = frames[i];
      const next = frames[i + 1];
      const marks = this.eventsBetween(tick - maxEffectTicks, tick)
        .filter(event => tick - event.tick < effectTicks[event.kind]);
      board.renderSnapshot(current.frame, next?.frame, next?.events, marks, tick);
      lastTick = tick;
      return current;
    },
  };
}

export function createArena(canvas, initial) {
  const {colors, tank, teams = null} = initial;
  const ctx = canvas.getContext("2d");
  const background = document.createElement("canvas");
  const wallContext = background.getContext("2d");
  const scale = Math.min(2, Math.max(1, devicePixelRatio));
  let {names} = initial;
  let buffer = [], marks = [], renderTick = 0, previousTime = null, running = false;
  // Keep one extra incoming frame for spectators without delaying player controls.
  const lead = initial.summary?.ranking?.some(row => row.kind === "human") ? 2 : 4;
  let packetMs = 1000 / 30, ticksPerMs = 0.06;
  const panel = document.querySelector("#performance-panel");
  const toggle = document.querySelector("#performance-toggle");
  let sampleStart = 0, draws = 0, lastPacket = 0, maxGap = 0;
  if (toggle && panel) toggle.onclick = () => {
    panel.hidden = !panel.hidden;
    toggle.setAttribute("aria-pressed", String(!panel.hidden));
  };
  let wallRects = [], arenaDiag = 1300;

  function teamColor(seat, fallback = "#20202a") {
    return seat != null && colors[seat] ? colors[seat] : fallback;
  }

  function pointInWalls(x, y) {
    for (const [l, t, r, b] of wallRects) {
      if (x > l + EPS && x < r - EPS && y > t + EPS && y < b - EPS) return true;
    }
    return false;
  }

  function sweepPointWalls(x, y, dx, dy) {
    if (dx * dx + dy * dy <= EPS * EPS) return null;
    let best = Infinity;
    let normals = [];
    const minX = Math.min(x, x + dx), maxX = Math.max(x, x + dx);
    const minY = Math.min(y, y + dy), maxY = Math.max(y, y + dy);
    for (const [l, t, r, b] of wallRects) {
      if (minX > r + EPS || maxX < l - EPS || minY > b + EPS || maxY < t - EPS) continue;
      if (Math.abs(dx) <= EPS && !(x > l + EPS && x < r - EPS)) continue;
      if (Math.abs(dy) <= EPS && !(y > t + EPS && y < b - EPS)) continue;
      const [nearX, farX] = slab(x, dx, l, r);
      const [nearY, farY] = slab(y, dy, t, b);
      const enter = Math.max(nearX, nearY);
      if (enter < -EPS || enter > 1 + EPS || Math.min(farX, farY) <= enter + EPS) continue;
      const cands = [];
      if (Math.abs(enter - nearX) <= EPS) cands.push([dx > 0 ? -1 : 1, 0]);
      if (Math.abs(enter - nearY) <= EPS) cands.push([0, dy > 0 ? -1 : 1]);
      for (const n of cands) {
        if (enter < best - EPS) {
          best = enter;
          normals = [n];
        } else if (Math.abs(enter - best) <= EPS) {
          best = Math.min(best, enter);
          if (!normals.some(o => o[0] === n[0] && o[1] === n[1])) normals.push(n);
        }
      }
    }
    return normals.length ? {fraction: Math.max(0, Math.min(1, best)), normals} : null;
  }

  function traceLaserPreview(vehicle, tanks, maxBounces) {
    const ux = Math.cos(vehicle.angle), uy = Math.sin(vehicle.angle);
    const mx = vehicle.x + ux * tank.muzzle_offset;
    const my = vehicle.y + uy * tank.muzzle_offset;
    if (pointInWalls(vehicle.x, vehicle.y) || pointInWalls(mx, my)
        || sweepPointWalls(vehicle.x, vehicle.y, mx - vehicle.x, my - vehicle.y)) {
      return null;
    }
    const points = [[mx, my]];
    let x = mx, y = my, vx = ux, vy = uy, bounces = 0, hitTarget = null;
    let budget = (maxBounces + 1) * arenaDiag;
    while (budget > EPS) {
      const dx = vx * budget, dy = vy * budget;
      const wall = sweepPointWalls(x, y, dx, dy);
      const wallT = wall ? wall.fraction : Infinity;
      let hitT = Infinity;
      for (const other of tanks) {
        if (other.id === vehicle.id && bounces === 0) continue;
        const t = sweepCircle(x, y, dx, dy, other.x, other.y, tank.radius);
        if (t !== null && t < wallT - EPS && t < hitT) {
          hitT = t;
          hitTarget = other.id;
        }
      }
      if (hitT < Infinity) {
        x += dx * hitT;
        y += dy * hitT;
        points.push([x, y]);
        break;
      }
      if (!wall) {
        points.push([x + dx, y + dy]);
        break;
      }
      x += dx * wallT;
      y += dy * wallT;
      points.push([x, y]);
      if (bounces >= maxBounces) break;
      bounces += 1;
      const [nx, ny] = wall.normals[0];
      if (wall.normals.slice(1).some(([ox, oy]) => Math.abs(nx * oy - ny * ox) > EPS)) {
        vx = -vx;
        vy = -vy;
      } else {
        const dot = vx * nx + vy * ny;
        vx -= 2 * dot * nx;
        vy -= 2 * dot * ny;
      }
      budget *= (1 - wallT);
    }
    return {points, hitTarget};
  }

  function drawLaserGuide(vehicle, tanks, maxBounces, tick) {
    const preview = traceLaserPreview(vehicle, tanks, maxBounces);
    if (!preview || preview.points.length < 2) return;
    const color = teamColor(vehicle.id, "#7ce8f2");
    const pts = preview.points;
    ctx.save();
    ctx.lineCap = "round";
    ctx.setLineDash([6, 6]);
    ctx.lineDashOffset = -(tick * 0.45);
    for (let i = 0; i < pts.length - 1; i++) {
      const fade = Math.max(0.15, 0.56 - i * 0.032);
      ctx.globalAlpha = fade;
      ctx.strokeStyle = color;
      ctx.lineWidth = i === 0 ? 1.9 : 1.5;
      ctx.beginPath();
      ctx.moveTo(pts[i][0], pts[i][1]);
      ctx.lineTo(pts[i + 1][0], pts[i + 1][1]);
      ctx.stroke();
    }
    ctx.setLineDash([]);
    for (let i = 1; i < pts.length - 1; i++) {
      ctx.globalAlpha = Math.max(0.18, 0.45 - i * 0.025);
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(pts[i][0], pts[i][1], 2.1, 0, Math.PI * 2);
      ctx.fill();
    }
    if (preview.hitTarget !== null) {
      const [hx, hy] = pts.at(-1);
      const pulse = 4.5 + 1.5 * Math.sin(tick * 0.35);
      ctx.globalAlpha = 0.78;
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.arc(hx, hy, pulse, 0, Math.PI * 2);
      ctx.stroke();
      ctx.fillStyle = "#ffffff";
      ctx.beginPath();
      ctx.arc(hx, hy, 2.0, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  function setArena(arena) {
    const halfWall = (arena.wall_width || 6) / 2;
    wallRects = arena.walls.map(([x1, y1, x2, y2]) => [
      Math.min(x1, x2) - halfWall, Math.min(y1, y2) - halfWall,
      Math.max(x1, x2) + halfWall, Math.max(y1, y2) + halfWall,
    ]);
    arenaDiag = Math.hypot(arena.width, arena.height) + 16;
    canvas.width = background.width = Math.round((arena.width + 8) * scale);
    canvas.height = background.height = Math.round((arena.height + 8) * scale);
    wallContext.setTransform(scale, 0, 0, scale, 4 * scale, 4 * scale);
    wallContext.fillStyle = "#e7e6e2";
    wallContext.fillRect(-4, -4, arena.width + 8, arena.height + 8);

    // Subtle tactical cell grid on the floor (cached once per round)
    const step = arena.cell_size || 80;
    wallContext.strokeStyle = "rgba(48, 50, 66, 0.055)";
    wallContext.lineWidth = 1;
    wallContext.beginPath();
    for (let gx = step; gx < arena.width; gx += step) {
      wallContext.moveTo(gx, 0);
      wallContext.lineTo(gx, arena.height);
    }
    for (let gy = step; gy < arena.height; gy += step) {
      wallContext.moveTo(0, gy);
      wallContext.lineTo(arena.width, gy);
    }
    wallContext.stroke();

    // Soft wall drop shadow for clean depth separation
    wallContext.save();
    wallContext.strokeStyle = "rgba(28, 30, 44, 0.16)";
    wallContext.lineWidth = arena.wall_width + 2;
    wallContext.lineCap = "square";
    wallContext.beginPath();
    for (const [x1,y1,x2,y2] of arena.walls) {
      wallContext.moveTo(x1 + 1.2, y1 + 1.8);
      wallContext.lineTo(x2 + 1.2, y2 + 1.8);
    }
    wallContext.stroke();
    wallContext.restore();

    // Main maze walls
    wallContext.strokeStyle = "#323240";
    wallContext.lineWidth = arena.wall_width;
    wallContext.lineCap = "square";
    wallContext.beginPath();
    for (const [x1,y1,x2,y2] of arena.walls) {
      wallContext.moveTo(x1,y1);
      wallContext.lineTo(x2,y2);
    }
    wallContext.stroke();
  }

  function drawBox(box, markerScale, tick, maxTicks) {
    const icon = boxIcons[box.kind];
    if (!icon) return;
    const pulse = 1 + 0.06 * Math.sin(tick * 0.14);
    const ratio = maxTicks > 0 ? Math.max(0, Math.min(1, box.life_ticks / maxTicks)) : 1;
    ctx.save();
    ctx.translate(box.x, box.y);
    ctx.scale(markerScale, markerScale);

    // Ambient beacon glow so powerups stand out clearly
    ctx.save();
    ctx.globalAlpha = 0.22 + 0.12 * Math.sin(tick * 0.14);
    ctx.beginPath();
    ctx.arc(0, 0, 19 * pulse, 0, Math.PI * 2);
    ctx.fillStyle = icon.color;
    ctx.fill();
    ctx.restore();

    // Crate body
    ctx.save();
    ctx.scale(pulse * 0.88, pulse * 0.88);
    ctx.beginPath();
    ctx.roundRect(-13, -13, 26, 26, 5);
    ctx.fillStyle = "#211f27";
    ctx.fill();
    ctx.strokeStyle = icon.color;
    ctx.lineWidth = 2.2;
    ctx.stroke();
    ctx.fillStyle = icon.color;
    ctx.fill(icon.shape);
    ctx.restore();

    // Remaining box lifetime ring
    ctx.beginPath();
    ctx.strokeStyle = icon.color;
    ctx.globalAlpha = ratio < 0.22 ? (0.45 + 0.55 * Math.abs(Math.sin(tick * 0.35))) : 0.72;
    ctx.lineWidth = 1.8;
    ctx.arc(0, 0, 17, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * ratio);
    ctx.stroke();

    ctx.restore();
  }

  function drawProjectile(shot, tick, burstMaxTicks) {
    const color = teamColor(shot.owner_id);
    if (shot.kind === "guided") {
      ctx.save();
      ctx.translate(shot.x, shot.y);
      ctx.rotate(shot.angle);

      // Animated thruster plume
      const flame = 4.5 + 3 * Math.sin(tick * 0.9 + (shot.id || 0));
      ctx.beginPath();
      ctx.moveTo(-5, -2.1);
      ctx.lineTo(-5 - flame, 0);
      ctx.lineTo(-5, 2.1);
      ctx.closePath();
      ctx.fillStyle = "#ffcb6b";
      ctx.fill();

      // Team-colored guided warhead body
      ctx.beginPath();
      ctx.moveTo(9.5, 0);
      ctx.lineTo(2.5, -3);
      ctx.lineTo(-6, -4.6);
      ctx.lineTo(-4.2, 0);
      ctx.lineTo(-6, 4.6);
      ctx.lineTo(2.5, 3);
      ctx.closePath();
      ctx.fillStyle = color;
      ctx.strokeStyle = "#221e28";
      ctx.lineWidth = 1.4;
      ctx.lineJoin = "round";
      ctx.fill();
      ctx.stroke();

      // Bright nose highlight
      ctx.beginPath();
      ctx.arc(3.5, 0, 1.5, 0, Math.PI * 2);
      ctx.fillStyle = "#ffffff";
      ctx.fill();
      ctx.restore();
      return;
    }

    if (shot.kind === "burst") {
      const speed = Math.hypot(shot.vx || 0, shot.vy || 0);
      if (speed > 1) {
        const ux = (shot.vx || 0) / speed;
        const uy = (shot.vy || 0) / speed;
        const tailLen = 14;
        const grad = ctx.createLinearGradient(shot.x, shot.y, shot.x - ux * tailLen, shot.y - uy * tailLen);
        grad.addColorStop(0, "#ff944d");
        grad.addColorStop(1, "rgba(255,148,77,0)");
        ctx.save();
        ctx.globalAlpha = 0.65;
        ctx.strokeStyle = grad;
        ctx.lineWidth = 5;
        ctx.lineCap = "round";
        ctx.beginPath();
        ctx.moveTo(shot.x, shot.y);
        ctx.lineTo(shot.x - ux * tailLen, shot.y - uy * tailLen);
        ctx.stroke();
        ctx.restore();
      }
      const ratio = burstMaxTicks > 0 && shot.life_ticks != null
        ? Math.max(0, Math.min(1, shot.life_ticks / burstMaxTicks)) : 1;
      const blinkFreq = ratio < 0.3 ? 0.85 : 0.32;
      const pulse = 0.5 + 0.5 * Math.sin(tick * blinkFreq + (shot.id || 0));

      ctx.save();
      ctx.translate(shot.x, shot.y);

      // Fuse glow aura
      ctx.globalAlpha = 0.25 + 0.28 * pulse;
      ctx.fillStyle = "#ff944d";
      ctx.beginPath();
      ctx.arc(0, 0, 8.2 + pulse * 1.8, 0, Math.PI * 2);
      ctx.fill();

      // Countdown ring
      ctx.globalAlpha = 0.88;
      ctx.strokeStyle = ratio < 0.3 ? "#ff4d2e" : "#ffb36b";
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.arc(0, 0, 7.6, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * ratio);
      ctx.stroke();

      // Main heavy round shell
      ctx.globalAlpha = 1;
      ctx.beginPath();
      ctx.arc(0, 0, 5.1, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      ctx.strokeStyle = "#1e1f29";
      ctx.lineWidth = 1.6;
      ctx.stroke();

      // Glowing core spark
      ctx.beginPath();
      ctx.arc(0, 0, 2.1, 0, Math.PI * 2);
      ctx.fillStyle = pulse > 0.55 ? "#fff6d6" : "#ff944d";
      ctx.fill();
      ctx.restore();
      return;
    }

    if (shot.kind === "frag") {
      const speed = Math.hypot(shot.vx || 0, shot.vy || 0);
      if (speed > 1) {
        const ux = (shot.vx || 0) / speed;
        const uy = (shot.vy || 0) / speed;
        const tailLen = 9.5;
        const grad = ctx.createLinearGradient(shot.x, shot.y, shot.x - ux * tailLen, shot.y - uy * tailLen);
        grad.addColorStop(0, "#ffb84d");
        grad.addColorStop(1, "rgba(255,184,77,0)");
        ctx.save();
        ctx.globalAlpha = 0.72;
        ctx.strokeStyle = grad;
        ctx.lineWidth = 2.2;
        ctx.lineCap = "round";
        ctx.beginPath();
        ctx.moveTo(shot.x, shot.y);
        ctx.lineTo(shot.x - ux * tailLen, shot.y - uy * tailLen);
        ctx.stroke();
        ctx.restore();
      }
      ctx.save();
      ctx.beginPath();
      ctx.arc(shot.x, shot.y, 2.2, 0, Math.PI * 2);
      ctx.fillStyle = "#fff1b8";
      ctx.fill();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.1;
      ctx.stroke();
      ctx.restore();
      return;
    }

    // Regular bullet: team-colored core + subtle motion streak + dark outline for crisp contrast
    const speed = Math.hypot(shot.vx || 0, shot.vy || 0);
    if (speed > 1) {
      const ux = (shot.vx || 0) / speed;
      const uy = (shot.vy || 0) / speed;
      const tailLen = 9;
      const grad = ctx.createLinearGradient(shot.x, shot.y, shot.x - ux * tailLen, shot.y - uy * tailLen);
      grad.addColorStop(0, color);
      grad.addColorStop(1, "rgba(255,255,255,0)");
      ctx.save();
      ctx.globalAlpha = 0.55;
      ctx.strokeStyle = grad;
      ctx.lineWidth = 2.6;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(shot.x, shot.y);
      ctx.lineTo(shot.x - ux * tailLen, shot.y - uy * tailLen);
      ctx.stroke();
      ctx.restore();
    }

    ctx.save();
    ctx.beginPath();
    ctx.arc(shot.x, shot.y, 3.0, 0, Math.PI * 2);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.strokeStyle = "#1e1f29";
    ctx.lineWidth = 1.2;
    ctx.stroke();

    // Subtle specular highlight so dark/saturated colors still pop
    ctx.beginPath();
    ctx.arc(shot.x - 0.8, shot.y - 0.8, 0.9, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(255,255,255,0.75)";
    ctx.fill();
    ctx.restore();
  }

  function drawShieldDome(x, y, shieldTicks, maxTicks, tick) {
    const ratio = maxTicks > 0 ? Math.max(0, Math.min(1, shieldTicks / maxTicks)) : 1;
    const expiring = shieldTicks < 90; // < 1.5s left
    const blink = expiring ? (0.55 + 0.45 * Math.sin(tick * 0.55)) : (0.85 + 0.15 * Math.sin(tick * 0.2));
    const domeR = tank.radius + 7;
    const baseHex = expiring ? "#ffb84d" : "#56e3b8";

    ctx.save();
    ctx.translate(x, y);

    // Translucent radial energy bubble
    const grad = ctx.createRadialGradient(0, 0, tank.radius * 0.4, 0, 0, domeR);
    grad.addColorStop(0, expiring ? "rgba(255, 196, 92, 0.05)" : "rgba(86, 227, 184, 0.07)");
    grad.addColorStop(0.7, expiring ? "rgba(255, 184, 77, 0.20)" : "rgba(64, 214, 198, 0.24)");
    grad.addColorStop(1, expiring ? "rgba(255, 160, 48, 0.46)" : "rgba(52, 194, 178, 0.48)");
    ctx.globalAlpha = blink;
    ctx.beginPath();
    ctx.arc(0, 0, domeR, 0, Math.PI * 2);
    ctx.fillStyle = grad;
    ctx.fill();

    // Crisp outer rim
    ctx.strokeStyle = baseHex;
    ctx.lineWidth = 2.4;
    ctx.stroke();

    // Rotating glossy energy arcs on the dome surface
    const spin = tick * 0.07;
    ctx.strokeStyle = "rgba(255, 255, 255, 0.78)";
    ctx.lineWidth = 2;
    ctx.lineCap = "round";
    for (let i = 0; i < 2; i++) {
      const a0 = spin + i * Math.PI;
      ctx.beginPath();
      ctx.arc(0, 0, domeR - 3, a0, a0 + 0.85);
      ctx.stroke();
    }

    // Remaining duration progress arc outside the dome
    ctx.globalAlpha = 0.92;
    ctx.strokeStyle = expiring ? "#ff8c2e" : "#1f8c79";
    ctx.lineWidth = 2.6;
    ctx.beginPath();
    ctx.arc(0, 0, domeR + 3.5, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * ratio);
    ctx.stroke();

    ctx.restore();
  }

  function drawHeldBadge(x, y, item, tick) {
    const icon = boxIcons[item.kind];
    if (!icon) return;

    // If carrying an UNACTIVATED shield, show a subtle pulsing dashed readiness halo around the tank
    if (item.kind === "shield") {
      ctx.save();
      ctx.translate(x, y);
      ctx.strokeStyle = icon.color;
      ctx.globalAlpha = 0.52 + 0.25 * Math.sin(tick * 0.16);
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 5]);
      ctx.beginPath();
      ctx.arc(0, 0, tank.radius + 6.5, tick * 0.03, tick * 0.03 + Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }

    // Compact floating powerup badge beside tank top-right
    const bx = x + tank.radius + 7;
    const by = y - tank.radius - 4;
    ctx.save();
    ctx.translate(bx, by);
    ctx.beginPath();
    ctx.arc(0, 0, 10, 0, Math.PI * 2);
    ctx.fillStyle = "#211f27";
    ctx.fill();
    ctx.strokeStyle = icon.color;
    ctx.lineWidth = 1.8;
    ctx.stroke();
    ctx.scale(0.68, 0.68);
    ctx.fillStyle = icon.color;
    ctx.fill(icon.shape);
    ctx.restore();

    if (item.charges > 1) {
      ctx.save();
      ctx.font = "bold 10px system-ui";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = "#211f27";
      ctx.beginPath();
      ctx.arc(bx + 8, by + 7, 6, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = icon.color;
      ctx.fillText(String(item.charges), bx + 8, by + 7.5);
      ctx.restore();
    }
  }

  function drawFloatingText(x, y, text, color, alpha) {
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.font = "bold 13px system-ui, 'Microsoft YaHei', sans-serif";
    ctx.textAlign = "center";
    ctx.lineWidth = 3.5;
    ctx.strokeStyle = "#1f2029";
    ctx.fillStyle = color;
    ctx.strokeText(text, x, y);
    ctx.fillText(text, x, y);
    ctx.restore();
  }

  function drawMarks(tick) {
    for (const mark of marks) {
      const age = tick - mark.tick;
      const duration = effectTicks[mark.kind];
      if (!duration || age < 0 || age >= duration) continue;
      const p = age / duration;
      const alpha = 1 - p;

      ctx.save();
      if (mark.kind === "laser") {
        const color = teamColor(mark.seat, "#ff4d6d");
        ctx.lineCap = "round";
        ctx.lineJoin = "round";
        // Outer team-colored glow
        ctx.globalAlpha = alpha * 0.45;
        ctx.strokeStyle = color;
        ctx.lineWidth = 9 * (1 - p * 0.45);
        ctx.beginPath();
        ctx.moveTo(...mark.points[0]);
        for (const pt of mark.points.slice(1)) ctx.lineTo(...pt);
        ctx.stroke();
        // Mid saturated team beam
        ctx.globalAlpha = alpha * 0.95;
        ctx.strokeStyle = color;
        ctx.lineWidth = 4.2 * (1 - p * 0.3);
        ctx.stroke();
        // Inner white-hot core
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1.6;
        ctx.stroke();
        // Bounce point sparks
        for (let i = 1; i < mark.points.length - 1; i++) {
          const [bx, by] = mark.points[i];
          ctx.beginPath();
          ctx.arc(bx, by, 3.5 + p * 5, 0, Math.PI * 2);
          ctx.fillStyle = color;
          ctx.globalAlpha = alpha * 0.7;
          ctx.fill();
        }
      } else if (mark.kind === "bounce") {
        const color = teamColor(mark.seat, "#ae651b");
        ctx.globalAlpha = alpha * 0.85;
        ctx.strokeStyle = color;
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(mark.x, mark.y, 3.5 + p * 6.5, 0, Math.PI * 2);
        ctx.stroke();
      } else if (mark.kind === "projectile_end" && mark.cause === "wall") {
        ctx.globalAlpha = alpha * 0.45;
        ctx.fillStyle = "#ff9d47";
        ctx.beginPath();
        ctx.arc(mark.x, mark.y, 5 + p * 16, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = alpha * 0.95;
        ctx.strokeStyle = "#f1ade9";
        ctx.lineWidth = 2.4 * (1 - p * 0.45);
        ctx.beginPath();
        ctx.arc(mark.x, mark.y, 4 + p * 18, 0, Math.PI * 2);
        ctx.stroke();
      } else if (mark.kind === "burst_exploded") {
        const color = teamColor(mark.seat, "#ff944d");
        ctx.globalAlpha = alpha * 0.42;
        ctx.fillStyle = "#ff944d";
        ctx.beginPath();
        ctx.arc(mark.x, mark.y, 8 + p * 34, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = alpha * 0.95;
        ctx.strokeStyle = "#fff3c4";
        ctx.lineWidth = 3.2 * (1 - p * 0.5);
        ctx.beginPath();
        ctx.arc(mark.x, mark.y, 6 + p * 38, 0, Math.PI * 2);
        ctx.stroke();
        ctx.globalAlpha = alpha * 0.85;
        ctx.strokeStyle = color;
        ctx.lineWidth = 2.2 * (1 - p * 0.4);
        ctx.beginPath();
        ctx.arc(mark.x, mark.y, 10 + p * 26, 0, Math.PI * 2);
        ctx.stroke();
      } else if (mark.kind === "pickup") {
        const icon = boxIcons[mark.item];
        const color = icon ? icon.color : "#7cf2b2";
        const label = icon ? "+ " + icon.label : "+ 道具";
        ctx.globalAlpha = alpha * 0.85;
        ctx.strokeStyle = color;
        ctx.lineWidth = 3 * (1 - p * 0.5);
        ctx.beginPath();
        ctx.arc(mark.x, mark.y, tank.radius + 4 + p * 24, 0, Math.PI * 2);
        ctx.stroke();
        drawFloatingText(mark.x, mark.y - tank.radius - 20 - p * 18, label, color, alpha);
      } else if (mark.kind === "used") {
        if (mark.item === "shield") {
          ctx.globalAlpha = alpha * 0.9;
          ctx.strokeStyle = "#56e3b8";
          ctx.lineWidth = 3.5 * (1 - p * 0.4);
          ctx.beginPath();
          ctx.arc(mark.x, mark.y, tank.radius + 8 + p * 22, 0, Math.PI * 2);
          ctx.stroke();
          drawFloatingText(mark.x, mark.y - tank.radius - 22 - p * 14, "护盾开启!", "#7cf2b2", alpha);
        }
      } else if (mark.kind === "shield_blocked") {
        ctx.globalAlpha = alpha * 0.4;
        ctx.fillStyle = "#7cf2b2";
        ctx.beginPath();
        ctx.arc(mark.x, mark.y, tank.radius + 10 + p * 18, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 3;
        ctx.beginPath();
        ctx.arc(mark.x, mark.y, tank.radius + 10 + p * 26, 0, Math.PI * 2);
        ctx.stroke();
        drawFloatingText(mark.x, mark.y - tank.radius - 24 - p * 16, "护盾抵挡!", "#a6ffcf", alpha);
      } else if (mark.kind === "eliminated") {
        const victimColor = teamColor(mark.seat, "#e34849");
        // Expanding fiery shockwave
        ctx.globalAlpha = alpha * 0.35;
        ctx.fillStyle = victimColor;
        ctx.beginPath();
        ctx.arc(mark.x, mark.y, 10 + p * 34, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = victimColor;
        ctx.lineWidth = 3.2 * (1 - p * 0.5);
        ctx.beginPath();
        ctx.arc(mark.x, mark.y, 12 + p * 36, 0, Math.PI * 2);
        ctx.stroke();
        // Radial hull debris sparks
        for (let i = 0; i < 8; i++) {
          const ang = (i * Math.PI) / 4 + 0.3;
          const r0 = 6 + p * 18;
          const r1 = 12 + p * 34;
          ctx.strokeStyle = i % 2 === 0 ? victimColor : "#ffcb6b";
          ctx.lineWidth = 2.5 * alpha;
          ctx.beginPath();
          ctx.moveTo(mark.x + Math.cos(ang) * r0, mark.y + Math.sin(ang) * r0);
          ctx.lineTo(mark.x + Math.cos(ang) * r1, mark.y + Math.sin(ang) * r1);
          ctx.stroke();
        }
        // Optional killer tag so players immediately tell who got the kill
        const attackers = [...new Set((mark.hits || []).map(h => h.owner_id).filter(v => v != null))];
        let killNote = names[mark.seat] + " 淘汰";
        let noteColor = "#ffffff";
        if (attackers.length === 1) {
          const killer = attackers[0];
          if (killer === mark.seat) {
            killNote = names[mark.seat] + " 自伤出局";
            noteColor = "#ffd080";
          } else if (teams && teams[killer] && teams[killer] === teams[mark.seat]) {
            killNote = names[killer] + " 误伤队友 " + names[mark.seat];
            noteColor = "#ffb84d";
          } else {
            killNote = names[killer] + " 击杀 " + names[mark.seat];
            noteColor = teamColor(killer, "#ffffff");
          }
        }
        drawFloatingText(mark.x, mark.y - 16 - p * 22, killNote, noteColor, alpha);
      }
      ctx.restore();
    }
    marks = marks.filter(mark => tick - mark.tick < (effectTicks[mark.kind] || 0));
  }

  function draw(state, tick) {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.drawImage(background, 0, 0);
    ctx.setTransform(scale, 0, 0, scale, 4 * scale, 4 * scale);

    if (state.boxes?.length) {
      const logicalWidth = canvas.width / scale;
      const markerScale = Math.max(1, (14 / 28) * logicalWidth / (canvas.clientWidth || logicalWidth));
      const maxBox = state.box_max_ticks || 900;
      for (const box of state.boxes) drawBox(box, markerScale, tick, maxBox);
    }

    const laserMaxBounces = state.laser_max_bounces || 12;
    for (const vehicle of state.tanks) {
      if (state.items?.[vehicle.id]?.kind === "laser") {
        drawLaserGuide(vehicle, state.tanks, laserMaxBounces, tick);
      }
    }

    const burstMax = state.burst_max_ticks || 150;
    for (const shot of state.projectiles) drawProjectile(shot, tick, burstMax);

    const shieldMax = state.shield_max_ticks || 480;
    for (const vehicle of state.tanks) {
      const {id,x,y,angle} = vehicle;
      const held = state.items?.[id];
      if (initial.focus?.seat === id) {
        ctx.save();
        ctx.translate(x, y);
        const r = tank.radius + 7;
        ctx.strokeStyle = initial.focus.color;
        ctx.lineWidth = 3;
        ctx.lineCap = "round";
        for (let corner = 0; corner < 4; corner++) {
          ctx.beginPath();
          ctx.moveTo(r - 9, r);
          ctx.lineTo(r, r);
          ctx.lineTo(r, r - 9);
          ctx.stroke();
          ctx.rotate(Math.PI / 2);
        }
        ctx.restore();
      }
      drawTank(ctx, x, y, angle, colors[id], tank);
      if (vehicle.shield_ticks > 0) {
        drawShieldDome(x, y, vehicle.shield_ticks, shieldMax, tick);
      } else if (held) {
        drawHeldBadge(x, y, held, tick);
      }
      if (vehicle.shield_ticks > 0 && held) {
        drawHeldBadge(x, y, held, tick);
      }
      ctx.font = "bold 15px system-ui";
      ctx.textAlign = "center";
      ctx.lineWidth = 4;
      ctx.strokeStyle = "#e7e6e2";
      ctx.fillStyle = "#25262e";
      if (initial.focus?.seat === id) {
        ctx.fillStyle = initial.focus.color;
        ctx.font = "bold 18px system-ui";
      }
      const labelY = y - tank.radius - (vehicle.shield_ticks > 0 || initial.focus?.seat === id ? 15 : 9);
      ctx.strokeText(names[id], x, labelY);
      ctx.fillText(names[id], x, labelY);
    }

    // Draw combat/pickup/shield/elimination visual effects on top for maximum readability
    drawMarks(tick);
  }

  const blend = (a,b,fraction) => a + (b - a) * fraction;
  function blendAngle(a, b, fraction) {
    return a + Math.atan2(Math.sin(b - a), Math.cos(b - a)) * fraction;
  }
  function alongPath(start, end, turns, fraction) {
    const points = [start, ...turns, end];
    const lengths = points.slice(1).map((point,i) => Math.hypot(point.x-points[i].x, point.y-points[i].y));
    let distance = lengths.reduce((sum, length) => sum+length, 0) * fraction;
    for (let i=0; i<lengths.length; i++) {
      const length = lengths[i];
      if (length > 0 && distance < length) {
        const a=points[i], b=points[i+1];
        return {
          x: blend(a.x, b.x, distance / length),
          y: blend(a.y, b.y, distance / length),
          vx: b.x - a.x,
          vy: b.y - a.y,
        };
      }
      distance -= length;
    }
    const prev = points.at(-2) || start;
    return {x: end.x, y: end.y, vx: end.x - prev.x, vy: end.y - prev.y};
  }
  function between(a, b, events, tick) {
    const fraction = (tick - a.tick) / (b.tick - a.tick);
    const tanks = a.tanks.map(vehicle => {
      const next = b.tanks.find(other => other.id === vehicle.id);
      if (!next) return vehicle;
      return {
        ...vehicle,
        x: blend(vehicle.x, next.x, fraction),
        y: blend(vehicle.y, next.y, fraction),
        angle: blendAngle(vehicle.angle, next.angle, fraction),
        shield_ticks: blend(vehicle.shield_ticks || 0, next.shield_ticks || 0, fraction),
      };
    });
    const previous = new Map(a.projectiles.map(shot => [shot.id, shot]));
    const following = new Map(b.projectiles.map(shot => [shot.id, shot]));
    const spawned = new Map(), ended = new Map(), turns = new Map();
    for (const event of events) {
      if (event.kind === "shot") spawned.set(event.id, event);
      else if (event.kind === "projectile_end") ended.set(event.id, event);
      else if (event.kind === "bounce") {
        if (!turns.has(event.id)) turns.set(event.id, []);
        turns.get(event.id).push(event);
      }
    }
    const projectiles = [];
    const ids = new Set([...previous.keys(), ...spawned.keys()]);
    for (const id of ids) {
      const first = spawned.get(id), last = ended.get(id);
      const start = previous.get(id) || first, end = following.get(id) || last;
      const begin = first ? first.tick : a.tick, finish = last ? last.tick+1 : b.tick;
      if (tick < begin || tick >= finish) continue;
      const progress = (tick-begin)/(finish-begin);
      const point = end ? alongPath(start,end,turns.get(id) || [],progress) : start;
      const kind = start.kind || start.projectile;
      const owner_id = start.owner_id ?? start.seat ?? end?.owner_id ?? null;
      const angle = kind === "guided" ? blendAngle(start.angle, end?.angle ?? start.angle, progress) : null;
      const life_ticks = start.life_ticks != null && end?.life_ticks != null
        ? blend(start.life_ticks, end.life_ticks, progress) : (start.life_ticks ?? end?.life_ticks ?? null);
      projectiles.push({...point, id, kind, owner_id, angle, life_ticks});
    }
    return {...a, tanks, projectiles};
  }
  let animationFrame = null;
  function animate(now) {
    if (!running) {
      animationFrame = null;
      return;
    }
    animationFrame = requestAnimationFrame(animate);
    if (!buffer.length) return;
    const latest = buffer.at(-1).frame.tick;
    if (previousTime === null) {
      if (latest-renderTick < lead) return;
      previousTime = now;
    }
    if (latest-renderTick > 10) renderTick = latest-lead;
    renderTick = Math.min(latest, renderTick + (now-previousTime)*ticksPerMs);
    previousTime = now;
    while (buffer.length > 1 && buffer[1].frame.tick <= renderTick) buffer.shift();
    const current = buffer[0].frame;
    const next = buffer[1];
    draw(next ? between(current,next.frame,next.events,renderTick) : current, renderTick);
    draws++;
    if (panel && now - sampleStart >= 1000) {
      const fps = Math.round(draws * 1000 / (now - sampleStart));
      const tps = buffer.at(-1).frame.server_tps;
      const gap = Math.round(Math.max(maxGap, now - lastPacket));
      panel.textContent = `模拟 ${tps ?? "…"} TPS · 绘制 ${fps} FPS · 最大收帧间隔 ${gap} ms`;
      sampleStart = now;
      draws = maxGap = 0;
    }
  }

  setArena(initial.arena);
  draw(initial.frame, 0);

  return {
    start(arena, frame, roster) {
      names = roster;
      setArena(arena);
      marks = [];
      renderTick = frame.tick;
      buffer = [{frame, events:[]}];
      previousTime = null;
      packetMs = 1000 / 30;
      ticksPerMs = 0.06;
      sampleStart = lastPacket = performance.now();
      draws = maxGap = 0;
      if (panel) panel.textContent = "正在测量…";
      running = true;
      if (animationFrame === null) animationFrame = requestAnimationFrame(animate);
      draw(frame, renderTick);
    },
    update(frame, events) {
      const now = performance.now();
      if (initial.adaptive_playout && buffer.at(-1)?.frame.tick > 0) {
        // Each packet covers two ticks. Follow the measured cadence when AI
        // decisions run long, correcting drift toward the existing buffer lead.
        packetMs += (Math.min(100, now - lastPacket) - packetMs) / 5;
        const drift = frame.tick - renderTick - lead;
        ticksPerMs = packetMs <= 35 && Math.abs(drift) < 1.5 ? 0.06
          : Math.min(0.066, (2 / packetMs) * Math.max(0.65, 1 + drift * 0.12));
      }
      maxGap = Math.max(maxGap, now - lastPacket);
      lastPacket = now;
      buffer.push({frame, events});
      marks.push(...events.filter(event => event.kind in effectTicks));
    },
    finish(frame, events = []) {
      running = false;
      buffer = [];
      marks.push(...events.filter(event => event.kind in effectTicks));
      if (frame) draw(frame, frame.tick);
    },
    setBoard(arena, roster) {
      if (roster) names = roster;
      running = false;
      buffer = [];
      marks = [];
      setArena(arena);
    },
    renderSnapshot(aFrame, bFrame, intervalEvents, activeMarks, tick) {
      running = false;
      marks = activeMarks ? activeMarks.slice() : [];
      const t = tick ?? aFrame.tick;
      const frame = (bFrame && bFrame.tick > aFrame.tick && t > aFrame.tick)
        ? between(aFrame, bFrame, intervalEvents || [], t)
        : aFrame;
      draw(frame, t);
    },
  };
}
