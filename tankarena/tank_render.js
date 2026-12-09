function drawTank(ctx, x, y, angle, color, tank) {
  const halfLength = tank.body_length / 2;
  const halfWidth = tank.body_width / 2;
  const track = tank.body_width * 0.19;
  const darkFill = color === "#1e2028" || color === "#000000";
  const ink = "#30313e";
  const outline = darkFill ? "#b8bcc8" : ink;
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(angle);
  ctx.fillStyle = ink;
  ctx.fillRect(-halfLength, -halfWidth, tank.body_length, tank.body_width);
  ctx.fillStyle = color;
  ctx.fillRect(-halfLength + 2, track - halfWidth, tank.body_length - 4, tank.body_width - 2 * track);
  if (darkFill) {
    ctx.strokeStyle = outline;
    ctx.lineWidth = 1.2;
    ctx.strokeRect(-halfLength + 2, track - halfWidth, tank.body_length - 4, tank.body_width - 2 * track);
  }
  ctx.strokeStyle = outline;
  ctx.lineWidth = 1.5;
  ctx.fillRect(4, -3, tank.muzzle_offset - 4, 6);
  ctx.strokeRect(4, -3, tank.muzzle_offset - 4, 6);
  ctx.beginPath();
  ctx.arc(-1, 0, tank.body_width * 0.27, 0, Math.PI * 2);
  ctx.fill();
  ctx.stroke();
  ctx.fillStyle = darkFill ? "#9093a3" : "#6b6c79";
  for (let position = -halfLength + 4; position < halfLength - 1; position += 6) {
    ctx.fillRect(position, -halfWidth + 1.5, 2, track - 3);
    ctx.fillRect(position, halfWidth - track + 1.5, 2, track - 3);
  }
  ctx.restore();
}
