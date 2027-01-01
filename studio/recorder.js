// The microphone's side of the recorder in ui.html. It runs on the browser's audio thread and hands over every sample
// it is given, in small blocks. Nothing here leaves the page.
registerProcessor("studio-recorder", class extends AudioWorkletProcessor {
  constructor() { super(); this.block = new Float32Array(1024); this.n = 0; }
  process(inputs) {
    const x = inputs[0][0];
    if (x) for (let i = 0; i < x.length; i++) {
      this.block[this.n++] = x[i];
      if (this.n === this.block.length) {
        this.port.postMessage(this.block, [this.block.buffer]);
        this.block = new Float32Array(1024); this.n = 0;
      }
    }
    return true;
  }
});
