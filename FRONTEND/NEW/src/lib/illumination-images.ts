export type IlluminationChannel='h'|'p'|'d'|'n';
export type IlluminationImages=Partial<Record<IlluminationChannel,File>>;
export const ILLUMINATION_IMAGE_PATTERN=/\.(bmp|tif|tiff)$/i;
export const FOCUS_IMAGE_PATTERN=/\.(bmp|tif|tiff|png)$/i;

const LABELS:Record<IlluminationChannel,string>={h:'Telecentric Brightfield',d:'Dark Field',n:'Diffuse Brightfield',p:'Phase Contrast'};
// Numbered dataset labels match the backend parser, independently of live camera serials.
const CHANNEL_MARKERS:Record<string,IlluminationChannel>={'1':'h','2':'d','3':'n','4':'p',h:'h',d:'d',n:'n',p:'p',b:'h'};
const markerPattern=/#([1-4])(?=$|[. _-])|[. _-]([bhdnp])(?=$|[. _-])/gi;

function lastIlluminationMarker(stem:string):RegExpMatchArray|undefined{
  return Array.from(stem.matchAll(markerPattern)).at(-1);
}

export function inferIlluminationChannel(filename:string):IlluminationChannel|null{
  const stem=filename.replace(FOCUS_IMAGE_PATTERN,'').toLowerCase();
  const marker=lastIlluminationMarker(stem);
  if(marker)return CHANNEL_MARKERS[marker[1]||marker[2]];
  const matches:IlluminationChannel[]=[];
  if(/dark[\s._-]*field|dunkel/.test(stem))matches.push('d');
  if(/phase[\s._-]*contrast|phasen/.test(stem))matches.push('p');
  if(/telecentric|telezentr/.test(stem))matches.push('h');
  if(/diffus(?:e|ed)?|spot/.test(stem))matches.push('n');
  return matches.length===1?matches[0]:null;
}

function illuminationImageGroup(filename:string):string|null{
  const stem=filename.replace(FOCUS_IMAGE_PATTERN,'').toLowerCase();
  const marker=lastIlluminationMarker(stem);
  if(marker&&marker.index!==undefined){
    const left=stem.slice(0,marker.index).replace(/_fj(?:-d\d+)?$|[. _-]+$/i,'');
    return (left+stem.slice(marker.index+marker[0].length)).replace(/^[. _-]+|[. _-]+$/g,'')||null;
  }
  const base=stem.replace(/(?:_fj(?:-d\d+)?)?#[1-4]$|\.([hdnp])$|[\s._-]*(?:dark[\s._-]*field|phase[\s._-]*contrast|telecentric(?:[\s._-]*(?:bright[\s._-]*field|bf))?|diffus(?:e|ed)?(?:[\s._-]*(?:bright[\s._-]*field|bf))?|spot|dunkel|phasen)$/,'').replace(/[\s._-]+$/,'');
  return base||null;
}

type ImageMappingResult={ok:true;images:IlluminationImages}|{ok:false;message:string};

export function mapIlluminationImages(files:readonly File[],focus=false):ImageMappingResult{
  if(files.length<(focus?2:3)||files.length>4)return {ok:false,message:'Select one lens with up to four images.'};
  const invalid=files.find(file=>!(focus?FOCUS_IMAGE_PATTERN:ILLUMINATION_IMAGE_PATTERN).test(file.name));
  if(invalid)return {ok:false,message:`Unsupported image: ${invalid.name}. Use ${focus?'BMP, TIFF or PNG':'BMP or TIFF'} files.`};
  const images:IlluminationImages={};
  for(const file of files){
    const channel=inferIlluminationChannel(file.name);
    if(!channel)return {ok:false,message:`Cannot identify illumination for ${file.name}. Use #1–#4, .h/.d/.n/.p, or a descriptive illumination name; otherwise load it into one slot manually.`};
    if(images[channel])return {ok:false,message:`Two images match ${LABELS[channel]}. Choose one image per illumination.`};
    images[channel]=file;
  }
  const groups=files.map(file=>illuminationImageGroup(file.name)).filter((group):group is string=>!!group);
  if(groups.length>1&&new Set(groups).size>1)return {ok:false,message:'These images appear to belong to different lenses. Select one lens at a time.'};
  return {ok:true,images};
}
