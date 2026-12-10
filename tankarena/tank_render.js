function drawTank(ctx, x, y, angle, color, tank) {
  const halfLength = tank.body_length / 2;
  const halfWidth = tank.body_width / 2;
  const scale = tank.body_width / 30;
  const track = tank.body_width * 0.19;
  const darkFill = color === "#1e2028" || color === "#000000";
  const ink = "#30313e";
  const outline = darkFill ? "#b8bcc8" : ink;
  const barrelHalf = Math.max(2.1, 3 * scale);
  const barrelStart = 3.2 * scale;
  const inset = Math.max(1.4, 2 * scale);
  const treadStep = Math.max(4.2, 6 * scale);
  const treadWidth = Math.max(1.5, 2 * scale);
  const treadPad = Math.max(1.0, 1.5 * scale);
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(angle);
  ctx.fillStyle = ink;
  ctx.fillRect(-halfLength, -halfWidth, tank.body_length, tank.body_width);
  ctx.fillStyle = color;
  ctx.fillRect(-halfLength + inset, track - halfWidth, tank.body_length - 2 * inset, tank.body_width - 2 * track);
  if (darkFill) {
    ctx.strokeStyle = outline;
    ctx.lineWidth = Math.max(1.0, 1.2 * scale);
    ctx.strokeRect(-halfLength + inset, track - halfWidth, tank.body_length - 2 * inset, tank.body_width - 2 * track);
  }
  ctx.strokeStyle = outline;
  ctx.lineWidth = Math.max(1.1, 1.5 * scale);
  ctx.fillRect(barrelStart, -barrelHalf, tank.muzzle_offset - barrelStart, barrelHalf * 2);
  ctx.strokeRect(barrelStart, -barrelHalf, tank.muzzle_offset - barrelStart, barrelHalf * 2);
  ctx.beginPath();
  ctx.arc(-scale, 0, tank.body_width * 0.27, 0, Math.PI * 2);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = darkFill ? "#9093a3" : "#6b6c79";
  for (let position = -halfLength + treadStep * 0.65; position < halfLength - 1; position += treadStep) {
    ctx.fillRect(position, -halfWidth + treadPad, treadWidth, Math.max(1.2, track - treadPad * 2));
    ctx.fillRect(position, halfWidth - track + treadPad, treadWidth, Math.max(1.2, track - treadPad * 2));
  }
  ctx.restore();
}
