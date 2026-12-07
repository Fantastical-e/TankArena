const boxIcons = {
  laser: {color:"#7ce8f2", shape:new Path2D("M 1 -9 L -6 1 H -1 L -3 9 L 7 -2 H 2 L 5 -9 Z")},
  shield: {color:"#a4ed9d", shape:new Path2D("M 0 -8 L 7 -5 V 0 Q 7 5 0 9 Q -7 5 -7 0 V -5 Z")},
  mine: {color:"#ffd080", shape:new Path2D("M 0 -9 L 2 -5 L 7 -7 L 5 -2 L 9 0 L 5 2 L 7 7 L 2 5 L 0 9 L -2 5 L -7 7 L -5 2 L -9 0 L -5 -2 L -7 -7 L -2 -5 Z")},
  guided: {color:"#f1ade9", shape:new Path2D("M 0 -9 L 8 5 L 3 3 L 3 8 H -3 L -3 3 L -8 5 Z")},
};

export function createArena(canvas, initial) {
  const {colors, tank} = initial;
  const ctx = canvas.getContext("2d");
  const background = document.createElement("canvas");
  const wallContext = background.getContext("2d");
  const scale = Math.min(2, Math.max(1, devicePixelRatio));
  let {names} = initial;
  let buffer = [], marks = [], renderTick = 0, previousTime = null, running = false;
  const effectTicks = {bounce:9, laser:14, mine_exploded:14};
  function setArena(arena) {
    canvas.width = background.width = Math.round((arena.width + 8) * scale);
    canvas.height = background.height = Math.round((arena.height + 8) * scale);
    wallContext.setTransform(scale, 0, 0, scale, 4 * scale, 4 * scale);
    wallContext.fillStyle = "#e7e6e2";
    wallContext.fillRect(-4, -4, arena.width + 8, arena.height + 8);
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

  function drawBox(box, markerScale) {
    const icon = boxIcons[box.kind];
    if (!icon) return;
    ctx.save();
    ctx.translate(box.x, box.y);
    ctx.scale(markerScale, markerScale);
    ctx.beginPath();
    ctx.roundRect(-13, -13, 26, 26, 5);
    ctx.fillStyle = "#211f27";
    ctx.fill();
    ctx.strokeStyle = icon.color;
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.fillStyle = icon.color;
    ctx.fill(icon.shape);
    ctx.restore();
  }

  function drawProjectile(shot) {
    if (shot.kind === "guided") {
      ctx.save();
      ctx.translate(shot.x, shot.y);
      ctx.rotate(shot.angle);
      ctx.beginPath();
      ctx.moveTo(10, 0);
      ctx.lineTo(3, -3);
      ctx.lineTo(-7, -5);
      ctx.lineTo(-5, 0);
      ctx.lineTo(-7, 5);
      ctx.lineTo(3, 3);
      ctx.closePath();
      ctx.fillStyle = boxIcons.guided.color;
      ctx.strokeStyle = "#281d2c";
      ctx.lineWidth = 1.5;
      ctx.lineJoin = "round";
      ctx.fill();
      ctx.stroke();
      ctx.restore();
      return;
    }
    ctx.fillStyle = "#20202a";
    ctx.beginPath();
    ctx.arc(shot.x, shot.y, 3, 0, Math.PI * 2);
    ctx.fill();
  }

  function draw(state, tick) {
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.drawImage(background, 0, 0);
    ctx.setTransform(scale, 0, 0, scale, 4 * scale, 4 * scale);
    for (const mark of marks) {
      const age = tick - mark.tick;
      const duration = effectTicks[mark.kind];
      if (age < 0 || age >= duration) continue;
      ctx.globalAlpha = 1 - age / duration;
      ctx.beginPath();
      if (mark.kind === "laser") {
        ctx.strokeStyle = "#b52a42";
        ctx.lineWidth = 3;
        ctx.moveTo(...mark.points[0]);
        for (const point of mark.points.slice(1)) ctx.lineTo(...point);
      } else {
        ctx.strokeStyle = "#ae651b";
        ctx.lineWidth = 2;
        ctx.arc(mark.x, mark.y, mark.kind === "mine_exploded" ? 5 + age / 2 : 6, 0, Math.PI * 2);
      }
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
    marks = marks.filter(mark => tick - mark.tick < effectTicks[mark.kind]);
    if (state.boxes?.length) {
      const logicalWidth = canvas.width / scale;
      const markerScale = Math.max(1, (14 / 28) * logicalWidth / (canvas.clientWidth || logicalWidth));
      for (const box of state.boxes) drawBox(box, markerScale);
    }
    for (const mine of state.mines || []) {
      ctx.fillStyle = "#4a4038";
      ctx.beginPath();
      ctx.arc(mine.x, mine.y, 4, 0, Math.PI * 2);
      ctx.fill();
    }
    for (const shot of state.projectiles) drawProjectile(shot);
    for (const vehicle of state.tanks) {
      const {id,x,y,angle} = vehicle;
      if (vehicle.shield_ticks > 0) {
        ctx.beginPath();
        ctx.strokeStyle = "#437c85";
        ctx.lineWidth = 2;
        ctx.arc(x, y, tank.radius+8, 0, Math.PI * 2);
        ctx.stroke();
      }
      drawTank(ctx, x, y, angle, colors[id], tank);
      ctx.font = "bold 15px system-ui";
      ctx.textAlign = "center";
      ctx.lineWidth = 4;
      ctx.strokeStyle = "#e7e6e2";
      ctx.fillStyle = "#25262e";
      const labelY = y - tank.radius - 9;
      ctx.strokeText(names[id], x, labelY);
      ctx.fillText(names[id], x, labelY);
    }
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
        return {x:blend(a.x,b.x,distance/length), y:blend(a.y,b.y,distance/length)};
      }
      distance -= length;
    }
    return end;
  }
  function between(a, b, events, tick) {
    const fraction = (tick - a.tick) / (b.tick - a.tick);
    const tanks = a.tanks.map(vehicle => {
      const next = b.tanks.find(other => other.id === vehicle.id);
      if (!next) return vehicle;
      return {...vehicle, x:blend(vehicle.x,next.x,fraction), y:blend(vehicle.y,next.y,fraction),
              angle:blendAngle(vehicle.angle,next.angle,fraction)};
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
      const angle = kind === "guided" ? blendAngle(start.angle, end?.angle ?? start.angle, progress) : null;
      projectiles.push({...point,kind,angle});
    }
    return {...a,tanks,projectiles};
  }
  function animate(now) {
    requestAnimationFrame(animate);
    if (!running || !buffer.length) return;
    const latest = buffer.at(-1).frame.tick;
    if (previousTime === null) {
      if (latest-renderTick < 2) return;
      previousTime = now;
    }
    if (latest-renderTick > 10) renderTick = latest-2;
    renderTick = Math.min(latest, renderTick + (now-previousTime)*0.06);
    previousTime = now;
    while (buffer.length > 1 && buffer[1].frame.tick <= renderTick) buffer.shift();
    const current = buffer[0].frame;
    const next = buffer[1];
    draw(next ? between(current,next.frame,next.events,renderTick) : current, renderTick);
  }

  setArena(initial.arena);
  draw(initial.frame, 0);
  requestAnimationFrame(animate);

  return {
    start(arena, frame, roster) {
      names = roster;
      setArena(arena);
      marks = [];
      renderTick = frame.tick;
      buffer = [{frame, events:[]}];
      previousTime = null;
      running = true;
      draw(frame, renderTick);
    },
    update(frame, events) {
      buffer.push({frame, events});
      marks.push(...events.filter(event => event.kind in effectTicks));
    },
    finish(frame, events = []) {
      running = false;
      buffer = [];
      marks.push(...events.filter(event => event.kind in effectTicks));
      if (frame) draw(frame, frame.tick);
    },
  };
}
