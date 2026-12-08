import { figure, applyStreamDelta } from '/assets/runtime.js';
import { mountViewer } from '/assets/viewer.js';

const token=new URL(location.href).searchParams.get('token');
const status=document.getElementById('status');
const chart=document.getElementById('chart');
const fig=figure();
const viewId=globalThis.crypto?.randomUUID?.()??`view-${Date.now()}-${Math.random()}`;
window.vesoraFigure=fig;
let socket, generation=0, mounted=false, reconnects=0, controller;
let buffers=new Map();
let applying=Promise.resolve();
let currentRevision=0, renderFailure=null, applyingView=true;
let binaryMode=false,transportVersion=2;
const viewerOptions={preserveTheme:true,theme:'dark',live:false,exportHTML:true};
let viewer;
fig.setInspectionEnabled(false);
const revisions=new Map();
let displayedHostRevision,pendingCoreRevision;
const trimRevisions=()=>{
  const displayed=fig.getInspectionState().displayedRevision,keys=[...revisions.keys()];
  const keep=new Set([keys.at(-1),keys.filter(key=>key<=displayed).at(-1),keys.filter(key=>pendingCoreRevision!==undefined&&key<=pendingCoreRevision).at(-1)]);
  for(const key of keys)if(!keep.has(key))revisions.delete(key);
};
const rememberRevision=revision=>{
  revisions.set(fig.getInspectionState().acceptedRevision,revision);
  trimRevisions();
};
const frameMetadata=()=>{
  const state=fig.getInspectionState();let covered;
  for(const [core,host]of revisions)if(core<=state.displayedRevision)covered=host;
  if(covered!==undefined)displayedHostRevision=covered;
  return {...state,revision:displayedHostRevision};
};
const endpoint=(path)=>`${path}${path.includes('?')?'&':'?'}token=${encodeURIComponent(token??'')}`;
const send=(message)=>{if(socket?.readyState===WebSocket.OPEN)socket.send(JSON.stringify(message));};
const reportFrame=()=>{if(transportVersion!==3)return;const state=frameMetadata();if(state.revision===undefined)return;send({type:'frame',revision:state.revision,frameId:state.frameId,mode:state.mode,snapshotId:state.snapshotId});};
fig.on('frame',reportFrame);fig.on('inspectionchange',reportFrame);
fig.on('framepending',state=>{pendingCoreRevision=state.displayedRevision;trimRevisions();});
for(const event of ['selection','click','viewchange','slicechange','representation','error'])fig.on(event,payload=>{
  if(event==='viewchange'&&applyingView)return;
  const frame=transportVersion===3&&event!=='error'?frameMetadata():undefined;
  // Linked selection can be emitted after draw/commit but before the frame hook.
  // Establish that completed frame's ownership before forwarding its event.
  if(frame)reportFrame();
  send({type:'event',event,payload,revision:frame?.revision??currentRevision,...(frame?{frameId:frame.frameId,snapshotId:frame.snapshotId}:{})});
});
async function apply(snapshot,revision=0){
  renderFailure=null;applyingView=true;chart.style.pointerEvents='none';
  const version=++generation;controller?.abort();controller=new AbortController();const signal=controller.signal;
  try{
    const next=new Map();
    // Bound simultaneous downloads; the source registry is swapped only once complete.
    for(let offset=0;offset<snapshot.sources.length;offset+=4){
      await Promise.all(snapshot.sources.slice(offset,offset+4).map(async source=>{
        const cached=buffers.get(source.id);
        if(cached?.version===source.version){next.set(source.id,cached);return;}
        const response=await fetch(endpoint(`/data/${encodeURIComponent(source.id)}?version=${source.version}`),{signal});
        if(!response.ok)throw new Error(`Data transfer failed (${response.status})`);
        next.set(source.id,{version:source.version,buffer:await response.arrayBuffer()});
      }));
    }
    if(version!==generation)return;
    fig.applySnapshot(snapshot,new Map([...next].map(([id,data])=>[id,data.buffer])));buffers=next;currentRevision=revision;
    if(!mounted){viewer=mountViewer(fig,chart,viewerOptions);mounted=true;}
    await fig.ready();if(version!==generation)return;
    applyingView=false;chart.style.pointerEvents='';
    status.textContent='';document.title=snapshot.figure.title||'Vesora';send({type:'ready',revision});
  }catch(error){if(error.name==='AbortError'||version!==generation)return;renderFailure=error;status.textContent=error.message;send({type:'event',event:'error',payload:{message:error.message},revision});}
}
async function exportFigure(requestId,options){
  try{let latest;do{latest=applying;await latest;}while(latest!==applying);if(renderFailure)throw renderFailure;const blob=await fig.savefig(options);const dataUrl=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsDataURL(blob);});send({type:'export',requestId,dataUrl});}
  catch(error){send({type:'export-error',requestId,message:error.message});}
}
function unpack(packet){
  if(!(packet instanceof ArrayBuffer)||packet.byteLength<4)throw new Error('Invalid binary transfer');
  const length=new DataView(packet).getUint32(0,true);
  if(length>packet.byteLength-4)throw new Error('Invalid transfer metadata length');
  const header=JSON.parse(new TextDecoder().decode(new Uint8Array(packet,4,length))),parts=[];
  let offset=4+length;
  for(const size of header.bufferLengths??[]){
    if(!Number.isSafeInteger(size)||size<0||size>packet.byteLength-offset)throw new Error('Invalid transfer buffer length');
    parts.push(packet.slice(offset,offset+size));offset+=size;
  }
  if(offset!==packet.byteLength)throw new Error('Unexpected binary transfer data');
  return {header,parts};
}
async function applyTransfer(header,parts){
  binaryMode=true;transportVersion=header.transportVersion===3?3:2;viewerOptions.live=transportVersion===3;fig.setInspectionEnabled(transportVersion===3);const version=++generation;controller?.abort();renderFailure=null;
  try{
    if(header.type==='stream-snapshot'){
      applyingView=true;chart.style.pointerEvents='none';
      if(parts.length!==header.snapshot.sources.length)throw new Error('Snapshot buffers do not match sources');
      currentRevision=header.revision;
      fig.applySnapshot(header.snapshot,new Map(header.snapshot.sources.map((source,i)=>[source.id,parts[i]])));
      fig.restoreStreaming(header.streams??{});
      if(!mounted){viewer=mountViewer(fig,chart,viewerOptions);mounted=true;}
      rememberRevision(header.revision);
      if(transportVersion===2)await fig.ready();
    }else{
      await applyStreamDelta(fig,header,parts,currentRevision,rememberRevision);
    }
    if(version!==generation)return;
    currentRevision=header.revision;applyingView=false;chart.style.pointerEvents='';status.textContent=header.inspectionRegistration==='unrecognized'?'The frozen view remains available locally. Return to live to restore Python callbacks.':'';
    send({type:'ack',transferId:header.transferId,revision:header.revision});
    reportFrame();
  }catch(error){
    if(version!==generation)return;
    if(header.type==='stream-snapshot'){
      renderFailure=error;status.textContent=String(error.message??error);
      send({type:'event',event:'error',payload:{message:String(error.message??error)},revision:header.revision});
      return;
    }
    status.textContent='Synchronizing the latest retained data…';
    send({type:'resync',revision:currentRevision,message:String(error)});
  }
}
async function exportSnapshot(header,parts){
  try{
    await applying;
    const source=new Map(header.snapshot.sources.map((item,i)=>[item.id,parts[i]]));
    const blob=await fig.savefigSnapshot(header.snapshot,source,header.options);
    const dataUrl=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsDataURL(blob);});
    send({type:'export',requestId:header.requestId,dataUrl});
  }catch(error){send({type:'export-error',requestId:header.requestId,message:String(error)});}
}
function connect(){
  socket=new WebSocket(`${location.protocol==='https:'?'wss':'ws'}://${location.host}${endpoint('/ws')}`);
  socket.binaryType='arraybuffer';
  socket.onopen=()=>{reconnects=0;const held=transportVersion===3?frameMetadata():undefined;send({type:'hello',transportVersion:2,supportedTransportVersions:[2,3],spectrogramRows:true,viewId,...(held?.mode==='frozen'&&held.revision!==undefined?{heldFrame:{revision:held.revision,frameId:held.frameId,snapshotId:held.snapshotId}}:{})});};
  socket.onmessage=event=>{
    if(event.data instanceof ArrayBuffer){
      try{const {header,parts}=unpack(event.data);if(header.type==='stream-export')void exportSnapshot(header,parts);else applying=applyTransfer(header,parts);}
      catch(error){send({type:'resync',message:String(error)});}return;
    }
    const message=JSON.parse(event.data);
    if(message.type==='snapshot'&&!binaryMode)applying=apply(message.snapshot,message.revision);
    else if(message.type==='export')void exportFigure(message.requestId,message.options);
  };
  socket.onclose=()=>{status.textContent='Python connection closed.';if(reconnects++<3)setTimeout(connect,1000*reconnects);};
  socket.onerror=()=>{status.textContent='Unable to connect to the Python figure.';};
}
window.addEventListener('beforeunload',()=>{controller?.abort();socket?.close();viewer?.dispose();fig.close();});
connect();
