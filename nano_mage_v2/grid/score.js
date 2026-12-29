// The answer key lives in this tab. Only the rendered board becomes video.
export const colors = ["red", "yellow", "blue"];
export const palette = {red:"#ef414e", yellow:"#ffcf22", blue:"#2876ef"};

function sample(items, n) {
  for (let i=0; i<n; i++) {
    const j = i + Math.floor(Math.random() * (items.length-i));
    [items[i],items[j]] = [items[j],items[i]];
  }
  return items.slice(0,n);
}

export function targets(rounds) {
  const order = [];
  while (order.length < rounds) order.push(...sample([...colors],3));
  return order.slice(0, rounds);
}

// Only for scoring free-choice commands. The agent receives the original words.
export function spokenColor(command) {
  const found = new Set(command.toLowerCase().match(/\b(?:red|yellow|blue)\b/g));
  return found.size===1 ? [...found][0] : null;
}

export function layout(rows, cols) {
  if (![rows,cols].every(n=>Number.isInteger(n) && n>=2 && n<=30)) throw Error("Use 2–30 rows and columns.");
  const positions = sample(Array.from({length:rows*cols},(_,i)=>i),3);
  const cell = Math.floor(768/Math.max(rows,cols));
  const location = i=>({row:Math.floor(i/cols)+1, column:i%cols+1});
  const cells = Object.fromEntries(colors.map((c,i)=>[c,location(positions[i])]));
  return {rows,cols,cell,cells,width:cols*cell,height:rows*cell};
}

export function score(board, target, point) {
  const expected = board.cells[target] ?? null;
  if (!point) return {expected, actual:null, clicked:null, hit:false};
  const [x,y] = point;
  if (![x,y].every(Number.isInteger) || x<0 || y<0 || x>=board.width || y>=board.height)
    throw Error("Click outside the grid.");
  // Grid lines and the surrounding padding are part of the nearest cell.
  const actual = {row:Math.floor(y/board.cell)+1, column:Math.floor(x/board.cell)+1};
  const clicked = colors.find(c=>board.cells[c].row===actual.row && board.cells[c].column===actual.column) || "empty";
  return {expected,actual,clicked,hit:target===clicked};
}

export function canvasPoint(rect, board, x, y) {
  const u=(x-rect.left)/rect.width, v=(y-rect.top)/rect.height;
  if(!(u>=0 && v>=0 && u<1 && v<1))return null;
  return [Math.floor(u*board.width),Math.floor(v*board.height)];
}

export function metrics(records) {
  const times = records.map(r=>r.latencyMs).filter(Number.isFinite).sort((a,b)=>a-b);
  const n = times.length;
  const hits = records.filter(r=>r.hit).length;
  return {
    hits, count:records.length, clicks:n,
    accuracy:records.length ? hits/records.length : null,
    mean:n ? times.reduce((a,b)=>a+b,0)/n : null,
    median:n ? (times[Math.floor((n-1)/2)]+times[Math.floor(n/2)])/2 : null,
    p95:n ? times[Math.ceil(.95*n)-1] : null,
  };
}

export function csv(records) {
  const header = ["round","mode","mouse","target_source","rows","columns","target","target_row","target_column",
    "command","clicked","clicked_row","clicked_column","outcome","latency_ms","command_to_click_ms"];
  const quote = value=>{
    const text = String(value??"");
    // Transcripts are untrusted spreadsheet input.
    const safe = /^[\s]*[=+@-]/.test(text) ? "'"+text : text;
    return '"'+safe.replaceAll('"','""')+'"';
  };
  return [header,...records.map(r=>[r.round,r.mode,r.mouse,r.targetSource,r.rows,r.cols,r.target,r.expected?.row,
    r.expected?.column,r.command,r.clicked,r.actual?.row,r.actual?.column,r.outcome,r.latencyMs,
    r.commandMs])].map(row=>row.map(quote).join(",")).join("\r\n")+"\r\n";
}
