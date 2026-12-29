// Worklet time is the audio sample clock, unaffected by throttled tab timers.
class Microphone extends AudioWorkletProcessor {
  constructor(){
    super();
    this.chunk=new Int16Array(3200);
    this.used=0;
    this.port.onmessage=()=>{
      if(this.used)this.flush();
      this.port.postMessage({done:true});
      this.closed=true;
    };
  }
  flush(){
    const pcm=this.chunk.slice(0,this.used);
    this.port.postMessage({first:this.first,pcm},[pcm.buffer]);
    this.used=0;
  }
  process(inputs){
    if(this.closed)return false;
    const samples=inputs[0]?.[0];
    if(samples)for(let i=0;i<samples.length;i++){
      if(!this.used)this.first=currentFrame+i;
      this.chunk[this.used++]=Math.max(-32768,Math.min(32767,Math.round(samples[i]*32768)));
      if(this.used===this.chunk.length)this.flush();
    }
    return true;
  }
}
registerProcessor("nanomage-microphone",Microphone);
