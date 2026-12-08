import {validateSpectrogramCadence} from './advanced';
import {decodeData} from './data';
import {Layer, type Figure} from './figure';
import {validateStreamState} from './streaming';
import type {DataDescriptor, NumericArray, SpectrogramSpecOptions, StreamState} from './types';

interface ChannelPatch {
  channel:string; sourceId:string; baseVersion:number; descriptor:DataDescriptor; bufferIndex:number;
}
interface Update {kind?:'spectrogram-rows'; layerId:string; state:StreamState; channels:ChannelPatch[]}
interface Transaction {revision:number; updates:Update[]}
interface Delta {
  transportVersion:number; revision:number; baseRevision:number; transactions?:Transaction[]; updates?:Update[];
}

/** Decode a complete wire packet before applying its transactions in host revision order. */
export async function applyStreamDelta(fig:Figure,header:Delta,parts:ArrayBuffer[],appliedRevision:number|undefined,
  rememberRevision:(revision:number)=>void):Promise<void>{
  if(header.baseRevision!==appliedRevision)throw new Error('Transfer revision mismatch');
  const modern=header.transportVersion===3;
  const transactions=modern?header.transactions:header.updates?.map(update=>({revision:header.revision,updates:[update]}));
  if(!Array.isArray(transactions)||!transactions.length)throw new Error('Invalid append transactions');
  const versions=new Map<string,number>(),usedBuffers=new Set<number>();
  const spectra=new Map<string,{state:StreamState;lastTime?:number;step?:number}>();
  let revision=header.baseRevision;
  const prepared=transactions.map(transaction=>{
    if(!Array.isArray(transaction.updates)||!transaction.updates.length)throw new Error('Invalid append transaction');
    if(modern&&(!Number.isSafeInteger(transaction.revision)||transaction.revision<=revision||transaction.revision>header.revision))throw new Error('Invalid transaction revision');
    revision=transaction.revision;
    const seen=new Set<string>();
    const updates=transaction.updates.map(update=>{
      if(seen.has(update.layerId))throw new Error('Duplicate layer in append transaction');
      seen.add(update.layerId);
      const layer=new Layer(fig,update.layerId),spec=layer.spec,state=fig.getStreamingState(layer.id);
      if(!state||state.streamId!==update.state.streamId)throw new Error('Stream epoch mismatch');
      const spectral=spec.kind==='spectrogram';
      if(spectral?(!modern||update.kind!=='spectrogram-rows'||transaction.updates.length!==1):update.kind!==undefined)
        throw new Error('Invalid stream update kind');
      const channels=spectral?['y','z']:Object.keys(spec.data);
      if(update.channels.length!==channels.length)throw new Error('Invalid append channels');
      const data:Record<string,NumericArray>={};
      for(const item of update.channels){
        if(!channels.includes(item.channel)||Object.hasOwn(data,item.channel)||spec.data[item.channel]!==item.sourceId||item.descriptor.id!==item.sourceId)
          throw new Error('Append channel source mismatch');
        const source=fig.registry.get(item.sourceId).descriptor,previous=versions.get(item.sourceId)??source.version;
        if(previous!==item.baseVersion||item.descriptor.version!==previous+1)throw new Error('Source revision mismatch');
        const matrix=spectral&&item.channel==='z';
        if(item.descriptor.dtype!==source.dtype||item.descriptor.shape.length!==(matrix?2:1)||
          (matrix&&item.descriptor.shape[1]!==source.shape[1]))throw new Error('Append dtype/shape mismatch');
        if(!Number.isInteger(item.bufferIndex)||!parts[item.bufferIndex]||usedBuffers.has(item.bufferIndex))throw new Error('Invalid append buffer index');
        data[item.channel]=decodeData(item.descriptor,parts[item.bufferIndex]);
        usedBuffers.add(item.bufferIndex);
        versions.set(item.sourceId,item.descriptor.version);
      }
      if(spectral){
        const retained=fig.registry.get(spec.data.y).values;
        const prior=spectra.get(layer.id)??{state,lastTime:retained.at(-1),
          step:spec.spectrogramTimeStep??(retained.length>=2?retained[1]-retained[0]:undefined)};
        const count=data.y.length,width=fig.registry.get(spec.data.x).descriptor.shape[0];
        if(!count||data.z.length!==count*width)throw new Error('Spectrogram append shape mismatch');
        const next=update.state;
        validateStreamState(next,Math.min(prior.state.maxPoints,prior.state.retained+count));
        if(next.maxPoints!==prior.state.maxPoints||next.revision!==prior.state.revision+1||next.nextSequence!==prior.state.nextSequence+count)
          throw new Error('Spectrogram stream sequence mismatch');
        if(data.y.some((value,i)=>!Number.isFinite(value)||value<=(i?data.y[i-1]:prior.lastTime??-Infinity)))throw new Error('Invalid appended spectrogram times');
        const step=validateSpectrogramCadence(data.y,prior.step,prior.lastTime);
        const view=fig.panelView(spec.panelId);
        if(view.yScale==='time'||view.yFormat?.kind==='date'){
          const firstKept=Math.max(0,count-next.maxPoints);
          if(data.y[firstKept]<-8.64e15||data.y[count-1]>8.64e15)throw new RangeError('Time coordinates must be within the JavaScript Date range');
        }
        if((spec.options as SpectrogramSpecOptions).valueScale==='db'&&data.z.some(value=>Number.isFinite(value)&&value<0))throw new Error('Negative spectrogram power');
        spectra.set(layer.id,{state:next,lastTime:data.y.at(-1),step});
      }else if(channels.some(channel=>data[channel].length!==data.x.length))throw new Error('Append channel lengths differ');
      return {layer,data,spectral};
    });
    return {revision,updates};
  });
  if(usedBuffers.size!==parts.length||modern&&revision!==header.revision)throw new Error('Incomplete append transfer');
  const pending:Promise<void>[]=[];
  for(const transaction of prepared){
    if(modern){
      const first=transaction.updates[0];
      if(first.spectral)await fig.appendSpectrogramRows(first.layer.id,first.data.y,first.data.z,{waitFor:'accepted'});
      else await fig.appendDataBatch(transaction.updates,{waitFor:'accepted'});
      rememberRevision(transaction.revision);
    }else{
      pending.push(fig.appendDataBatch(transaction.updates));
      if(pending.length===32){await Promise.all(pending);pending.length=0;}
    }
  }
  await Promise.all(pending);
}
