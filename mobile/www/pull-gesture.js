export class PullGesture {
  constructor(threshold = 64) { this.threshold = threshold; this.cancel(); }

  cancel() { this.tracking = false; this.captured = false; this.distance = 0; }

  begin(x, y, atTop, enabled = true) {
    this.cancel();
    if (!atTop || !enabled) return;
    this.x = x; this.y = y; this.tracking = true;
  }

  move(x, y, atTop = true) {
    if (!this.tracking) return { capture: false, distance: 0, ready: false };
    const dx = Math.abs(x - this.x), dy = y - this.y;
    if (!atTop || dy < -8 || (!this.captured && dx > 10 && dx > Math.abs(dy))) {
      this.cancel();
      return { capture: false, distance: 0, ready: false };
    }
    if (dy > 10 && dy > dx * 1.2) this.captured = true;
    this.distance = this.captured ? Math.min(104, Math.max(0, dy * 0.5)) : 0;
    return { capture: this.captured, distance: this.distance, ready: this.distance >= this.threshold };
  }

  end() {
    const refresh = this.tracking && this.captured && this.distance >= this.threshold;
    this.cancel();
    return refresh;
  }
}
