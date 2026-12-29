import test from "node:test";
import assert from "node:assert/strict";
import {Capture} from "../streams/capture.js";

// A stalled reader with a still-working display track. No devices are opened.
async function fixture(run){
  let now=0,closed=0,rateRequests=0,grabs=0;
  const frames=[];
  let finish;
  const stopped=new Promise(resolve=>{finish=()=>resolve({done:true});});
  const capture=new Capture(()=>{});
  const track=capture.track={
    readyState:"live",enabled:true,muted:false,
    async applyConstraints(){rateRequests++;}
  };
  const image={width:2560,height:1440,close(){closed++;}};
  class Processor {
    readable={getReader:()=>({read:()=>stopped,cancel:async()=>finish()})};
  }
  class Grab {
    async grabFrame(){grabs++;return image;}
  }
  class Canvas {
    getContext(){return {drawImage(){}};}
    async convertToBlob(){return {type:"image/jpeg"};}
  }
  const mocks={window:globalThis,MediaStreamTrackProcessor:Processor,ImageCapture:Grab,OffscreenCanvas:Canvas};
  const previous=new Map(Object.keys(mocks).map(k=>[k,globalThis[k]]));
  Object.assign(globalThis,mocks);
  capture.elapsed=()=>now;
  const stream=capture.start({
    ready:()=>true,
    frame:(stamp,blob,canvas)=>frames.push([stamp,blob.type,canvas.width,canvas.height])
  });
  try{
    await run({capture,track,frames,image,advance:()=>{now++;},stats:()=>[grabs,closed,rateRequests]});
  }finally{
    capture.release();
    await stream;
    for(const [k,v] of previous)if(v===undefined)delete globalThis[k];else globalThis[k]=v;
  }
}

test("a stalled stream can deliver two real samples from the selected track",()=>fixture(
  async({capture,advance,frames,stats})=>{
    await capture.requestFrame();
    advance();
    await capture.requestFrame();
    assert.deepEqual(frames,[[0,"image/jpeg",768,432],[1,"image/jpeg",768,432]]);
    assert.deepEqual(stats(),[2,2,1]);
  }
));

test("preview can request static samples before a command without duplicating the request",()=>fixture(
  async({capture,stats})=>{
    capture.requestFrameRate();
    assert.deepEqual(stats(),[0,0,1]);
    await capture.requestFrame();
    assert.deepEqual(stats(),[1,1,1]);
  }
));

test("an older stream encode cannot overwrite a requested sample",()=>fixture(
  async({capture,advance,frames,image})=>{
    let unblock;
    capture.canvas={
      getContext:()=>({drawImage(){}}),
      convertToBlob:()=>new Promise(resolve=>{unblock=resolve;})
    };
    const earlier=capture.encode(image);
    advance();
    await capture.requestFrame();
    unblock({type:"image/jpeg"});
    await earlier;
    assert.deepEqual(frames,[[1,"image/jpeg",768,432]]);
  }
));

test("rate changes use the last capture, tolerate early frames and skip missed slots",()=>fixture(
  async({capture,frames,image,stats})=>{
    const feed=async(...times)=>{for(const t of times)await capture.encode(image,t);};
    await feed(0,.1,.224,.25,.5);
    capture.setFPS(2);
    await feed(.76,1);
    capture.setFPS(8);
    await feed(1.06,1.125,1.25);
    capture.setFPS(10);
    capture.setFPS(10);
    capture.setFPS(30);
    await feed(1.3,1.349,1.45,3,3.02,3.1);
    assert.deepEqual(frames.map(f=>f[0]),[0,.224,.5,1,1.125,1.25,1.349,1.45,3,3.1]);
    assert.deepEqual(stats(),[0,0,4]);
  }
));

test("a track that rejects the minimum can still leave its previous idle cap",()=>fixture(
  async({capture,track})=>{
    const requests=[];
    track.applyConstraints=async({frameRate})=>{
      requests.push(frameRate);
      if(frameRate.min)throw Error("minimum unsupported");
    };
    capture.setFPS(2);
    capture.setFPS(10);
    await Promise.resolve();
    assert.deepEqual(requests.map(r=>[r.max,r.min]),[[2,2],[10,10],[10,undefined]]);
  }
));

test("a muted, disabled or ended track cannot provide fallback input",()=>fixture(
  async({capture,track,frames})=>{
    track.muted=true;
    await capture.requestFrame();
    track.muted=false;
    track.enabled=false;
    await capture.requestFrame();
    track.enabled=true;
    track.readyState="ended";
    await capture.requestFrame();
    assert.deepEqual(frames,[]);
  }
));
