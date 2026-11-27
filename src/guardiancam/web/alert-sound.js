const alertTones = {
  fall: {
    wave: "triangle", volume: 0.16,
    notes: [[0, 930, 0.14], [0.19, 1180, 0.14], [0.38, 930, 0.14], [0.57, 1180, 0.22]],
  },
  intrusion: {
    wave: "sine", volume: 0.12,
    notes: [[0, 440, 0.19], [0.23, 587, 0.28]],
  },
};

class AlertSound {
  constructor(onChange) {
    this.AudioContext = window.AudioContext || window.webkitAudioContext;
    this.onChange = onChange;
    this.enabled = true;
    this.context = null;
    this.queue = [];
    this.oscillators = new Set();
    this.lastNote = null;
  }

  get active() {
    return this.enabled && this.context?.state === "running";
  }

  async unlock() {
    if (!this.enabled || !this.AudioContext || this.active) return;
    try {
      if (!this.context) {
        this.context = new this.AudioContext();
        this.context.addEventListener("statechange", this.onChange);
      }
      await this.context.resume();
    } catch {
      // The browser can require another user gesture. The visual alert still works.
    }
    this.onChange();
  }

  toggle() {
    this.enabled = !this.active;
    if (!this.enabled) this.clear();
    this.onChange();
    if (this.enabled) void this.unlock();
  }

  clear() {
    this.queue.length = 0;
    this.lastNote = null;
    for (const oscillator of this.oscillators) oscillator.stop();
  }

  enqueue(kinds) {
    if (!this.active) return;
    this.queue.unshift(...kinds.filter(kind => kind === "fall"));
    this.queue.push(...kinds.filter(kind => kind === "intrusion"));
    if (!this.lastNote) this.playNext();
  }

  playNext() {
    if (!this.active || !this.queue.length) return;
    const { wave, volume, notes } = alertTones[this.queue.shift()];
    const start = this.context.currentTime + 0.035;
    for (const [offset, frequency, duration] of notes) {
      const time = start + offset;
      const oscillator = this.context.createOscillator();
      const gain = this.context.createGain();
      oscillator.type = wave;
      oscillator.frequency.value = frequency;
      gain.gain.setValueAtTime(0.001, time);
      gain.gain.exponentialRampToValueAtTime(volume, time + 0.025);
      gain.gain.exponentialRampToValueAtTime(0.001, time + duration);
      oscillator.connect(gain);
      gain.connect(this.context.destination);
      this.oscillators.add(oscillator);
      this.lastNote = oscillator;
      oscillator.onended = () => {
        oscillator.disconnect();
        gain.disconnect();
        this.oscillators.delete(oscillator);
        if (this.lastNote !== oscillator) return;
        this.lastNote = null;
        this.playNext();
      };
      oscillator.start(time);
      oscillator.stop(time + duration);
    }
  }
}
