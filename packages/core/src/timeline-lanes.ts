import type {EventTimelineSpecOptions, FigureSpec, LayerSpec} from './types';

export interface TimelineAxis {
  labels: string[];
  positions: Map<string,number>;
  visible: boolean;
}

/** Local lane codes stay in the source. Panels sharing y share their displayed positions. */
export function panelTimelineAxis(spec:FigureSpec,panelId='main'):TimelineAxis|undefined {
  const shared=spec.layout?.shareY;
  const timelines=spec.layers.filter(layer=>layer.kind==='eventTimeline'&&(shared||(layer.panelId??'main')===panelId));
  if(!timelines.length)return;
  const labels=new Set(spec.categories?.[`y:${shared?'shared':panelId}`]);
  for(const layer of timelines)for(const label of (layer.options as EventTimelineSpecOptions).lanes)labels.add(label);
  const ordered=[...labels];
  return {labels:ordered,positions:new Map(ordered.map((label,index)=>[label,index])),visible:timelines.some(layer=>layer.visible)};
}

export function timelineSlots(layer:LayerSpec,axis:TimelineAxis):number[] {
  return (layer.options as EventTimelineSpecOptions).lanes.map(label=>axis.positions.get(label)!);
}
