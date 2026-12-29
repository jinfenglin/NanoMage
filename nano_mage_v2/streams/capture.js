// Browser sources. Both channels report seconds since capture started.
const rate=16000;
export const IDLE_FPS=4;
const MAX_FPS=15;

export class Capture {
  constructor(onEnd){
    this.onEnd=onEnd;
    this.source="screen";
    this.last=-1;
    this.fps=IDLE_FPS;
    this.next=0;
  }

  async open(withVoice,microphone){
    this.screen=await navigator.mediaDevices.getDisplayMedia({
      video:{frameRate:{ideal:10,max:MAX_FPS}},audio:false,selfBrowserSurface:"exclude"
    });
    this.track=this.screen.getVideoTracks()[0];
    this.track.onended=this.onEnd;
    if(withVoice)await this.openMicrophone(microphone);
    this.source="monitor";
  }

  async openMicrophone(microphone){
    this.source="microphone";
    const audio={channelCount:1,echoCancellation:true,noiseSuppression:true};
    if(microphone)audio.deviceId={exact:microphone};
    this.mic=await navigator.mediaDevices.getUserMedia({
      video:false,audio
    });
    if(this.closed){this.release();return;}
    this.mic.getAudioTracks()[0].onended=this.onEnd;
    this.context=new AudioContext({sampleRate:rate});
    await this.context.audioWorklet.addModule("/microphone.js");
  }

  elapsed(){return (performance.now()-this.epoch)/1000;}

  setFPS(fps){
    if(this.closed||!Number.isInteger(fps)||fps<2||fps>MAX_FPS||fps===this.fps)return;
    this.fps=fps;
    this.next=this.last+1/fps;
    this.requestFrameRate();
  }

  requestFrameRate(){
    // Chrome can suppress samples from an unchanged desktop. A minimum
    // frame rate is permitted only after the display picker has resolved.
    if(this.requestedRate!==this.fps&&this.track?.applyConstraints){
      const fps=this.requestedRate=this.fps;
      // A source may not guarantee the minimum. Still lift the previous
      // maximum when leaving idle, and pace in software on every track.
      const frameRate={ideal:fps,max:fps};
      this.track.applyConstraints({frameRate:{...frameRate,min:fps}}).catch(()=>{
        if(!this.closed&&this.fps===fps)this.track.applyConstraints({frameRate}).catch(()=>{});
      });
    }
  }

  due(stamp){
    // A constrained track may deliver a frame one source tick early. Allow
    // a quarter period of jitter without bringing future deadlines forward.
    return stamp>this.last && stamp+.25/this.fps>=this.next;
  }

  async requestFrame(){
    const track=this.track;
    if(this.closed||!this.encode||!track||track.readyState!=="live"||!track.enabled)return;
    this.requestFrameRate();
    if(this.grabbing||track.muted||!window.ImageCapture)return;
    this.grabbing=true;
    let bitmap;
    try{
      // Stamp the request, never its completion. A delayed grab cannot
      // satisfy a later action's clock boundary or overtake a newer frame.
      const stamp=this.elapsed();
      try{bitmap=await new ImageCapture(track).grabFrame();}
      catch{return;} // The regular reader still runs on unsupported tracks.
      if(!this.closed&&track.readyState==="live"&&track.enabled&&!track.muted){
        await this.encode(bitmap,stamp,true);
      }
    }finally{
      bitmap?.close();
      this.grabbing=false;
    }
  }

  async start({frame,pcm,ready}){
    this.epoch=performance.now();
    this.requestFrameRate();
    if(this.mic)await this.captureAudio(pcm);
    if(this.closed)return;
    const encode=this.encode=async (image,stamp=this.elapsed(),requested=false)=>{
      if(this.closed||!this.due(stamp)||!ready())return;
      const width=image.displayWidth||image.videoWidth||image.width;
      const height=image.displayHeight||image.videoHeight||image.height;
      if(!width||!height)return;
      const scale=Math.min(1,768/Math.max(width,height));
      // A requested sample must not wait behind a stalled stream encoder.
      const slot=requested?"sampleCanvas":"canvas";
      const canvas=this[slot]??=window.OffscreenCanvas?
        new OffscreenCanvas(1,1):document.createElement("canvas");
      canvas.width=Math.round(width*scale);canvas.height=Math.round(height*scale);
      // Match the native sRGB check. Low-quality scaling aliases small text at 768 px.
      const ctx=canvas.getContext("2d",{alpha:false,colorSpace:"srgb"});
      ctx.imageSmoothingQuality="high";
      ctx.drawImage(image,0,0,canvas.width,canvas.height);
      const blob=canvas.convertToBlob?
        await canvas.convertToBlob({type:"image/jpeg",quality:.87}):
        await new Promise(resolve=>canvas.toBlob(resolve,"image/jpeg",.87));
      if(!this.closed&&blob&&this.due(stamp)&&ready()){
        // Preserve cadence under jitter. Drop missed slots after a long gap.
        const period=1/this.fps;
        this.next=(this.last<0||stamp-this.next>period/2?stamp:this.next)+period;
        this.last=stamp;
        frame(stamp,blob,canvas);
      }
    };
    // Read decoded frames independently of animation ticks in the visible tab.
    if(window.MediaStreamTrackProcessor){
      this.reader=new MediaStreamTrackProcessor({track:this.track,maxBufferSize:1}).readable.getReader();
      while(!this.closed){
        const {done,value}=await this.reader.read();
        if(done)break;
        try{await encode(value);}finally{value.close();}
      }
      if(!this.closed)this.onEnd();
    }else{
      const video=this.video=document.createElement("video");
      video.muted=true;video.playsInline=true;video.srcObject=this.screen;
      await video.play();
      if(!video.requestVideoFrameCallback)throw Error("Use a browser with video frame capture support.");
      const tick=async()=>{
        if(this.closed)return;
        try{await encode(video);}catch(error){this.onEnd(error);return;}
        if(!this.closed)video.requestVideoFrameCallback(tick);
      };
      video.requestVideoFrameCallback(tick);
    }
  }

  async captureAudio(pcm){
    this.epoch??=performance.now();
    const ctx=this.context;
    await ctx.resume();
    if(this.closed)return;
    const origin=this.elapsed()-ctx.currentTime;
    const node=this.worklet=new AudioWorkletNode(ctx,"nanomage-microphone",{
      channelCount:1,channelCountMode:"explicit"
    });
    node.onprocessorerror=()=>this.onEnd(new Error("Microphone processing stopped."));
    node.port.onmessage=({data})=>{
      if(data.done){this.flushed?.();return;}
      if(this.sealed)return;
      this.firstFrame??=data.first;
      this.offset??=Math.max(0,origin+this.firstFrame/rate);
      pcm(this.offset+(data.first-this.firstFrame)/rate,data.pcm);
    };
    const mute=ctx.createGain();
    mute.gain.value=0;
    ctx.createMediaStreamSource(this.mic).connect(node).connect(mute).connect(ctx.destination);
  }

  release(){
    this.closed=true;
    this.screen?.getTracks().forEach(t=>t.stop());
    this.mic?.getTracks().forEach(t=>t.stop());
    this.reader?.cancel().catch(()=>{});
    if(this.video)this.video.srcObject=null;
  }

  async close(){
    this.release();
    if(this.worklet){
      await new Promise(resolve=>{
        this.flushed=resolve;
        this.worklet.port.postMessage("flush");
        setTimeout(resolve,400);
      });
    }
    this.sealed=true;
    if(this.context)await this.context.close().catch(()=>{});
  }
}
