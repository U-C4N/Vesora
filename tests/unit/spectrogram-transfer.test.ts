import {expect, it} from 'vitest';
import {Figure, type Layer} from '../../packages/core/src/figure';
import {applyStreamDelta} from '../../packages/core/src/stream-transfer';

function packet(firstTime=0){
  const fig=new Figure();
  const line=fig.plot([0],[1]).enableStreaming({maxPoints:2});
  const spectrum=fig.spectrogram([firstTime,firstTime+1],[10,20],[[1,2],[3,4]],{maxRows:2});
  const parts:ArrayBuffer[]=[];
  function update(layer:Layer,number:number,data:Record<string,number[]>){
    const spectral=layer===spectrum, count=data.y.length, state=fig.getStreamingState(layer.id)!;
    const nextSequence=state.nextSequence+number*count,stable=Math.min(state.maxPoints,nextSequence);
    const channels=Object.entries(data).map(([channel,values])=>{
      const descriptor=fig.registry.get(layer.spec.data[channel]).descriptor;
      const addition=new Float64Array(values);
      return {channel,sourceId:descriptor.id,baseVersion:descriptor.version+number-1,bufferIndex:parts.push(addition.buffer)-1,
        descriptor:{...descriptor,version:descriptor.version+number,shape:channel==='z'?[count,2]:[count],byteLength:addition.byteLength}};
    });
    return {layerId:layer.id,...(spectral?{kind:'spectrogram-rows' as const}:{}),channels,
      state:{...state,nextSequence,revision:state.revision+number,retained:stable,evicted:nextSequence-stable}};
  }
  const header={transportVersion:3,baseRevision:5,revision:8,transactions:[
    {revision:6,updates:[update(spectrum,1,{y:[firstTime+2],z:[5,6]})]},
    {revision:7,updates:[update(line,1,{x:[1],y:[2]})]},
    {revision:8,updates:[update(spectrum,2,{y:[firstTime+3],z:[7,8]})]},
  ]};
  return {fig,line,spectrum,parts,header};
}

it('applies interleaved row and point transactions in revision order across ring eviction',async()=>{
  const {fig,line,spectrum,header,parts}=packet(),revisions:number[]=[];
  const frequency=fig.registry.get(spectrum.spec.data.x);
  await applyStreamDelta(fig,header,parts,5,rev=>revisions.push(rev));
  expect(revisions).toEqual([6,7,8]);
  expect(fig.registry.get(spectrum.spec.data.x)).toBe(frequency);
  expect(Array.from(fig.registry.get(spectrum.spec.data.y).values)).toEqual([2,3]);
  expect(Array.from(fig.registry.get(spectrum.spec.data.z).values)).toEqual([5,6,7,8]);
  expect(Array.from(fig.registry.get(line.spec.data.x).values)).toEqual([0,1]);
  expect(fig.getStreamingState(spectrum.id)).toEqual(header.transactions[2].updates[0].state);
  fig.close();
});

it.each(['cadence','state','width','version','revision'])('rejects a later bad %s before altering any layer',async fault=>{
  const {fig,header,parts}=packet(),before=fig.snapshot();
  const update=header.transactions[2].updates[0];
  if(fault==='cadence')parts[update.channels[0].bufferIndex]=new Float64Array([8]).buffer;
  if(fault==='state')update.state.nextSequence++;
  if(fault==='width')update.channels[1].descriptor.shape=[2,1];
  if(fault==='version')update.channels[0].baseVersion--;
  if(fault==='revision')header.transactions[2].revision++;
  const revisions:number[]=[];
  await expect(applyStreamDelta(fig,header,parts,5,rev=>revisions.push(rev))).rejects.toThrow();
  expect(fig.snapshot()).toEqual(before);
  expect(revisions).toEqual([]);
  fig.close();
});

it('rejects an out-of-range calendar row before committing earlier transactions',async()=>{
  const {fig,header,parts}=packet(8.64e15-2);
  fig.setView({yScale:'time'});
  const before=fig.snapshot(),revisions:number[]=[];
  await expect(applyStreamDelta(fig,header,parts,5,rev=>revisions.push(rev))).rejects.toThrow(/Date range/);
  expect(revisions).toEqual([]);
  expect(fig.snapshot()).toEqual(before);
  fig.close();
});

it('accepts increasing non-consecutive host revisions from earlier v3 senders',async()=>{
  const {fig,line,header,parts}=packet();
  const first=header.transactions[1].updates[0];
  const second=structuredClone(first);
  for(const [i,channel] of first.channels.entries()){
    channel.bufferIndex=i;
    second.channels[i].bufferIndex=i+2;
    second.channels[i].baseVersion++;
    second.channels[i].descriptor.version++;
  }
  second.state={...first.state,nextSequence:3,revision:2,evicted:1};
  header.transactions=[{revision:7,updates:[first]},{revision:10,updates:[second]}];
  header.revision=10;
  const revisions:number[]=[];
  await applyStreamDelta(fig,header,[...parts.slice(2,4),new Float64Array([2]).buffer,new Float64Array([3]).buffer],5,rev=>revisions.push(rev));
  expect(revisions).toEqual([7,10]);
  expect(Array.from(fig.registry.get(line.spec.data.x).values)).toEqual([1,2]);
  fig.close();
});
