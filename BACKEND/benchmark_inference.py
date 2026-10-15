"""Read-only native benchmark: no jobs, uploads, results, or history changes."""
import argparse
import json
import statistics
import time
from pathlib import Path
from app.core.config import settings
from app.services.halcon_adapter import NativeDsmHalconBridge

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--library',required=True)
    parser.add_argument('--samples',type=int,default=3)
    args=parser.parse_args()
    samples=[]
    for path in sorted((settings.storage_path/'catalogs').glob('*.json')):
        manifest=json.loads(path.read_text())
        if manifest.get('source_type')=='setup-upload':continue
        for sample in manifest.get('samples',[]):
            images={channel:item['absolute_path'] for channel,item in sample['images'].items()}
            if all(channel in images and Path(images[channel]).is_file() for channel in ('h','d','n','p')):
                samples.append(images)
                if len(samples)>=args.samples:break
        if len(samples)>=args.samples:break
    if not samples:raise RuntimeError('No existing complete four-camera dataset is available for benchmarking.')
    bridge=NativeDsmHalconBridge(args.library)
    records=[]
    for repeat in range(2):
        for index,images in enumerate(samples):
            started=time.perf_counter();result=bridge.inspect_lens(images);elapsed=(time.perf_counter()-started)*1000
            stages={key:value for key,value in result.get('measurements',{}).items() if key.endswith('_ms')}
            comparable={**result,'measurements':{key:value for key,value in result.get('measurements',{}).items() if not key.endswith('_ms')}}
            records.append({'sample':index,'repeat':repeat,'elapsed_ms':round(elapsed,3),'stages':stages,'output':comparable})
    warm=[row['elapsed_ms'] for row in records[1:]]
    print(json.dumps({'library':args.library,'cold_ms':records[0]['elapsed_ms'],'warm_mean_ms':round(statistics.mean(warm),3),'records':records},indent=2))

if __name__=='__main__':main()
