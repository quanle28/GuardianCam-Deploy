function overlayAt(frames, seconds) {
  const upcoming = frames.findIndex(frame => frame.seconds > seconds);
  const current = upcoming < 0 ? frames.at(-1) : frames[Math.max(0, upcoming - 1)];
  if (!current?.box || seconds - current.seconds > 0.24 || current.seconds - seconds > 0.05) return null;

  const next = upcoming > 0 ? frames[upcoming] : null;
  if (!next?.box || next.seconds - current.seconds > 0.24) return current;

  const weight = (seconds - current.seconds) / (next.seconds - current.seconds);
  return {
    ...current,
    box: current.box.map((value, index) => value + (next.box[index] - value) * weight),
  };
}

class VideoOverlay {
  constructor(player, canvas) {
    this.player = player;
    this.canvas = canvas;
    this.context = canvas.getContext("2d");
    this.frames = [];
    this.animation = 0;

    player.addEventListener("playing", () => this.schedule());
    for (const event of ["loadedmetadata", "seeked", "pause", "ended"]) {
      player.addEventListener(event, () => this.draw());
    }
    new ResizeObserver(() => this.draw()).observe(player);
  }

  setFrames(frames) {
    this.frames = frames;
    this.draw();
  }

  schedule() {
    if (this.animation) return;
    this.animation = requestAnimationFrame(() => {
      this.animation = 0;
      this.draw();
      if (!this.player.paused && !this.player.ended) this.schedule();
    });
  }

  draw() {
    const { canvas, context, player } = this;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!context || !width || !height) return;

    const density = window.devicePixelRatio || 1;
    const pixelWidth = Math.round(width * density);
    const pixelHeight = Math.round(height * density);
    if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
      canvas.width = pixelWidth;
      canvas.height = pixelHeight;
    }
    context.setTransform(density, 0, 0, density, 0, 0);
    context.clearRect(0, 0, width, height);

    const overlay = overlayAt(this.frames, player.currentTime);
    if (!overlay || !player.videoWidth || !player.videoHeight) return;

    const scale = Math.min(width / player.videoWidth, height / player.videoHeight);
    const imageWidth = player.videoWidth * scale;
    const imageHeight = player.videoHeight * scale;
    const left = (width - imageWidth) / 2;
    const top = (height - imageHeight) / 2;
    const project = ([x, y]) => [left + x * imageWidth, top + y * imageHeight];
    const [x1, y1] = project(overlay.box.slice(0, 2));
    const [x2, y2] = project(overlay.box.slice(2));
    const face = typeof overlay.similarity === "number";
    const unmatched = face && !overlay.matched;

    context.save();
    context.beginPath();
    context.rect(left, top, imageWidth, imageHeight);
    context.clip();
    context.lineWidth = 1;
    context.strokeStyle = unmatched ? "#ffb95b" : "#4cf29a";
    context.strokeRect(x1, y1, x2 - x1, y2 - y1);

    context.restore();
  }
}
