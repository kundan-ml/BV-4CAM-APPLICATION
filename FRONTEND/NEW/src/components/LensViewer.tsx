'use client';
import Link from 'next/link';
import { useEffect, useMemo, useState } from 'react';
import { Eye, EyeOff, Lock, Unlock, SlidersHorizontal,MousePointer2 } from 'lucide-react';
import { samplePreviewUrl, sampleThumbnailUrl } from '@/lib/api';
import { sampleCanvasViewKey } from '@/lib/canvas-view';
import { defectVisibleOnChannel } from '@/lib/inspection-display';
import type { Defect, Sample, StatusSymbolLegend } from '@/types';
import { InspectionCanvas,type CanvasPopupDetails } from './InspectionCanvas';

type Props = { popupDetails?:CanvasPopupDetails;legend?:StatusSymbolLegend|null;datasetId: string; sample: Sample | null; channel: string; defects: Defect[]; onChannel: (c: string) => void; labels: Record<string, string>; hold?: boolean; onHold?: () => void; selectedDefect?: number; onSelectDefect?:(index:number)=>void;bottomLensOffset?:{x:number;y:number};onProbe?: (p: { x: number; y: number; gray: number | null }) => void; processing?: boolean; workstation?: boolean; availablePositions?: number[]; onPosition?: (position: number) => void;capacity?:number;onDimensions?:(width:number,height:number)=>void;sharedDefectGeometry?:boolean };
export function LensViewer({ datasetId, sample, channel, defects, onChannel, labels, hold, onHold, selectedDefect = 0, onSelectDefect,bottomLensOffset,onProbe, processing = false, workstation = false, availablePositions = [], onPosition,capacity=16,onDimensions,sharedDefectGeometry=false,popupDetails,legend }: Props) {
  const [showDefects, setShowDefects] = useState(true); const [showCross, setShowCross] = useState(true);
  const [showProbe,setShowProbe]=useState(false);
  const channels = useMemo(() => sample ? Object.keys(sample.images).sort((a, b) => a === 'h' ? -1 : b === 'h' ? 1 : a === 'd' ? -1 : b === 'd' ? 1 : a.localeCompare(b)) : [], [sample]);
  const img = sample && channels.includes(channel) ? samplePreviewUrl(datasetId, sample, channel) : '';
  // DSM's regions use common registered lens geometry, not a camera-specific mask.
  const canvasDefects = defects.filter(defect => defectVisibleOnChannel(defect, channel, sharedDefectGeometry));
  const canvasSelectedDefect = selectedDefect < 0 ? -1 : canvasDefects.indexOf(defects[selectedDefect]);
  useEffect(() => { function key(e: KeyboardEvent) { if (e.key === 'F3') { e.preventDefault(); const i = Math.max(0, channels.indexOf(channel)); if (channels.length) onChannel(channels[(i + 1) % channels.length]) } if (e.key === 'F4') { e.preventDefault(); const i = Math.max(0, channels.indexOf(channel)); if (channels.length) onChannel(channels[(i - 1 + channels.length) % channels.length]) } if (e.key === 'F5') { e.preventDefault(); setShowDefects(v => !v) } } window.addEventListener('keydown', key); return () => window.removeEventListener('keydown', key) }, [channel, channels, onChannel]);
  return <section className={`glassPanel viewerPanel productionPanel premiumViewer ${workstation ? 'oakViewer' : ''} ${processing ? 'processing' : ''}`}>
    <div className="viewerCompactHeader">
      {/* <div className="viewerTitleInline"><h2>{workstation?'Inspection':'Inspection Viewer'}</h2><span>{sample?`WT-${String(sample.wt_index).padStart(4,'0')} · P${sample.position}`:'No lens selected'}</span></div> */}
      <div className="channelTabs productionChannelTabs premiumChannelTabs">{channels.map(c => <button key={c} className={c === channel ? 'active' : ''} onClick={() => onChannel(c)} title={`Switch to ${labels[c] || c}`}><span>{labels[c] || c.toUpperCase()}</span><small>.{c}</small></button>)}</div>
      
      {/* {onPosition &&
        <nav className="canvasPositionNav" aria-label="Lens positions">{Array.from({ length: 16 }, (_, index) => { const position = index + 1, available = availablePositions.includes(position); return <button key={position} className={sample?.position === position ? 'active' : ''} disabled={!available} onClick={() => onPosition(position)} title={available ? `Open position ${position}` : `Position ${position} has no image`} aria-label={`Position ${position}${available ? '' : ' unavailable'}`}>{position}</button> })}</nav>
        } */}
      {/* <div className="viewerUtility premiumViewerUtility"><Link href="" title="Image filters"><SlidersHorizontal/><span>Image Filters</span></Link>{onHold&&<button className={hold?'active':''} onClick={onHold} title={hold?'Release held lens':'Hold current lens'}>{hold?<Lock/>:<Unlock/>}<span>{hold?'Held':'Hold'}</span></button>}</div> */}
    </div>
    <div className="canvasFrame premiumCanvasFrame"><InspectionCanvas viewKey={sample?sampleCanvasViewKey(datasetId,sample.id):undefined} popupDetails={popupDetails} legend={legend} popupControls={<div className="canvasPopupChannels">{channels.map(c=><button type="button" key={c} aria-pressed={c===channel} onClick={()=>onChannel(c)}>{labels[c]||c}</button>)}<button type="button" className="canvasPopupOverlayToggle" aria-pressed={showDefects} onClick={()=>setShowDefects(value=>!value)}>{showDefects?<Eye size={15}/>:<EyeOff size={15}/>}Defect overlays</button></div>} live={processing} thumbnailUrl={sample && img ? sampleThumbnailUrl(datasetId,sample,channel) : undefined} onDimensions={onDimensions} imageUrl={img} defects={canvasDefects} selectedDefect={canvasSelectedDefect} showDefects={showDefects} showCrosshair={showCross} showProbe={showProbe} bottomLensOffset={bottomLensOffset} onSelectDefect={index=>onSelectDefect?.(index<0?-1:defects.indexOf(canvasDefects[index]))} onProbe={onProbe} /><div className="viewerFloating compactViewerTools"><button className={showDefects ? 'active' : ''} onClick={() => setShowDefects(v => !v)} aria-pressed={showDefects} title="Toggle defect overlays">{showDefects ? <Eye /> : <EyeOff />}<span>Defects</span></button><button className={showCross ? 'active' : ''} onClick={() => setShowCross(v => !v)} aria-pressed={showCross} title="Toggle center crosshair"><span className="crossGlyph">＋</span><span>Crosshair</span></button><button className={showProbe?'active':''} onClick={()=>setShowProbe(value=>!value)} aria-pressed={showProbe} title="Show image coordinates and gray value"><MousePointer2/><span>Pixel probe</span></button></div><div className="viewerPositionPill">Position <b>{sample?.position || '—'} / {capacity}</b></div></div>
  </section>
}
