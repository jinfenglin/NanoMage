import test from "node:test";
import assert from "node:assert/strict";
import {canvasPoint,colors,csv,layout,metrics,score,spokenColor,targets} from "../grid/score.js";

test("score the browser click within a scaled canvas, excluding its outline",()=>{
  const rect={left:55.5,top:115.75,width:300,height:200};
  const board=layout(8,12);
  assert.deepEqual(canvasPoint(rect,board,55.5,115.75),[0,0]);
  assert.deepEqual(canvasPoint(rect,board,205.5,215.75),[384,256]);
  assert.deepEqual(canvasPoint(rect,board,355.49,315.74),[767,511]);
  assert.equal(canvasPoint(rect,board,355.5,200),null);
  assert.equal(canvasPoint(rect,board,55,116),null);
  assert.equal(canvasPoint({...rect,width:0},board,55.5,160),null);
  assert.match(csv([{mouse:"real",command:"click blue"}]),/"real"/);
});

test("different cells and balanced target order",()=>{
  for (const [rows,cols] of [[2,2],[10,10],[30,2],[2,30],[9,7]]) {
    for(let i=0;i<30;i++){
      const board=layout(rows,cols);
      const {cell,cells,width,height}=board;
      assert.ok(Math.max(width,height)<=768);
      assert.equal(new Set(Object.values(cells).map(x=>JSON.stringify(x))).size,3);
      for (const target of colors) {
        const {row,column}=cells[target];
        const point=[column*cell-1,row*cell-1];
        assert.ok(score(board,target,point).hit);
        assert.ok(!score(board,colors.find(c=>c!==target),point).hit);
      }
    }
  }
  const series=targets(17);
  assert.equal(series.length,17);
  for(let i=0;i<15;i+=3)assert.equal(new Set(series.slice(i,i+3)).size,3);
  assert.throws(()=>layout(1,10));
  assert.throws(()=>layout(10,31));
});

test("boundaries, misses and unambiguous free choice",()=>{
  const cells={red:{row:1,column:1},blue:{row:1,column:2},yellow:{row:2,column:1}};
  const board={...layout(2,2),cells};
  assert.equal(score(board,"red",[0,0]).hit,true);
  assert.equal(score(board,"red",[384,0]).clicked,"blue");
  assert.equal(score(board,"red",[767,767]).clicked,"empty");
  assert.equal(score(board,"red",null).hit,false);
  assert.throws(()=>score(board,"red",[768,0]));
  assert.equal(spokenColor("Click the BLUE cell, please!"),"blue");
  assert.equal(spokenColor("red or blue"),null);
  assert.equal(spokenColor("ordered"),null);
});

test("absent clicks affect only accuracy, mean and median include misses",()=>{
  const list=[{hit:true,latencyMs:100},{hit:false,latencyMs:200},{hit:true,latencyMs:300},
    {hit:false,latencyMs:1000},{hit:false,latencyMs:null}];
  assert.deepEqual(metrics(list),{count:5,hits:2,clicks:4,accuracy:.4,mean:400,median:250,p95:1000});
  assert.equal(metrics(list.slice(0,3)).median,200);
  assert.equal(metrics([]).median,null);
  assert.equal(metrics([{hit:false,latencyMs:null}]).accuracy,0);
  assert.match(csv([{command:'=foo("secret")'}]), /"'=foo\(""secret""\)"/);
});
