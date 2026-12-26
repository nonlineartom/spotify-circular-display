/* Integrate the motor in turns per minute, using a monotonic clock. Only
   the printed vinyl rotates. The cover, lettering and key light stay put. */
let spin = null,
  angleReset = true;
const rest = (at) => ({ at, phase: 0, rpm: 0, target: 0, remaining: 0 });
let plan = rest(0);

function atTime(p, at) {
  const dt = Math.max(0, at - p.at),
    t = Math.min(p.remaining, dt);
  const rpm = t === p.remaining ? p.target : p.rpm + ((p.target - p.rpm) * t) / p.remaining;
  const turns = ((p.rpm + rpm) * t * 0.5 + p.target * (dt - t)) / 60000;
  return { at, phase: mod(p.phase + turns, 1), rpm, target: p.target, remaining: p.remaining - t };
}
function changeSpeed(p, at, target) {
  const q = atTime(p, at);
  return target === q.target ? q : { ...q, target, remaining: target > q.rpm ? 1350 : 820 };
}
function readMotor() {
  for (const a of [spin])
    if (a) {
      a.onfinish = null;
      a.cancel();
    }
  spin = null;
}
function follow(el, q) {
  if (!el) return null;
  const rotate = (degrees) => 'rotate(' + degrees + 'deg)';
  const start = 360 * q.phase;
  el.style.transform = rotate(start);
  if (q.remaining > 0.5 && q.rpm + q.target > 0) {
    const total = q.rpm + q.target;
    const end = start + (180 * total * q.remaining) / 60000;
    // Integrating a linear speed ramp gives a quadratic angle curve.
    // These are its exact cubic control points, including an interrupted ramp.
    const a = (2 * q.rpm) / (3 * total),
      b = 1 - (2 * q.target) / (3 * total);
    const easing = `cubic-bezier(.333333333,${a},.666666667,${b})`;
    return el.animate([{ transform: rotate(start) }, { transform: rotate(end) }], {
      duration: q.remaining,
      easing,
      fill: 'forwards',
    });
  }
  if (q.target === 0) return null;
  return el.animate([{ transform: rotate(start) }, { transform: rotate(start + 360) }], {
    duration: 60000 / q.target,
    iterations: Infinity,
    easing: 'linear',
  });
}
function motor() {
  readMotor();
  const t = performance.now();
  const freeze = exact || s.motion === 'still' || reduced.matches;
  if (angleReset || freeze) {
    plan = rest(t);
    angleReset = false;
  }
  const speed = s.motion === 'slow' ? 4 : nowRecord().format === 'Single' ? 45 : 100 / 3;
  plan = changeSpeed(
    plan,
    t,
    freeze ? 0 : s.view === 'welcome' ? 4 : s.play && !s.offline && !s.buffering ? speed : 0
  );
  const face = ['listen', 'deck', 'welcome'].includes(s.view) ? $('.rotor', panel) : null;
  if (freeze || document.hidden) {
    if (face) face.style.transform = 'none';
    return;
  }
  spin = follow(face, plan);
  const primary = spin;
  if (primary && Number.isFinite(primary.effect.getTiming().iterations)) {
    // A snap back to the current phase also covers a delayed finish callback.
    primary.onfinish = () => {
      if (primary === spin) motor();
    };
  }
}

function enter(prior) {
  if (!prior || prior === s.view || reduced.matches) return;
  // Animate the controls independently of the jacket.
  for (const el of $$(
    '.slice,.spokes,.titlebar,.cuthead,.albumactions,.transport,.navbar,.shelfactions,.scrub,.waiting,.speed-label,.track-index',
    panel
  )) {
    el.animate(
      [
        { opacity: 0, translate: '0 10px' },
        { opacity: 1, translate: '0 0' },
      ],
      { duration: 200, easing: 'cubic-bezier(.2,.8,.2,1)' }
    );
  }
}
