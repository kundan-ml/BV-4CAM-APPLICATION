"""Epoch 64: one GPU pass, exact cached threshold sweeps, GT-only reports.
Edit CONFIG or use --help. Never writes to input images or labels.
"""
from pathlib import Path
import csv
import argparse
import hashlib
import math
import time
import logging
import json
from datetime import datetime
from collections import Counter
import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

# CONFIG
MODEL = r'D:\REPORT_29\64epoch\last.pt'
IMAGES = r'D:\TESTING_one\test_tiledataset\test\images'
LABELS = r'D:\TESTING_one\test_tiledataset\test\labels'
OUTPUT = r'D:\REPORT_29\64epoch'
IMGSZ = (1120, 1344)  # Height, width
MERGE_IOU = 0.50  # Class-wise NMS after mapping tiles back
DEFAULT_CONF = 0.10
CLASS_CONF = {"DE": 0.03, "DB": 0.05, "MC": 0.05, "SI": 0.05, "DC": 0.05, "PI": 0.05}
# Cache at the organization minimum. Apply class thresholds offline.
CONF = 0.01
GRID = np.arange(1, 96, dtype=float) / 100
MAX_SWEEP_PASSES = 2  # coordinate sweeps; stop earlier if nothing changes
EXPECTED_IMAGES = 5619  # set None if switching to a different calibration dataset
MAX_DET = 300  # same per-tile limit as the previous evaluation
MATCH_IOU = 0.30
NMS_IOU = 0.70
DEVICE = 0
SAVE_VISUALS = False  # False: CSV reports only
LOG_EVERY = 25
# Missing label files are skipped, not assumed negative.
# Set True ONLY if annotations are exhaustive and all classes are rejectable.
VERIFIED_COMPLETE_LABELS = False


def iou(a,b):
    x1,y1=np.maximum(a[:2],b[:2]); x2,y2=np.minimum(a[2:],b[2:])
    inter=max(0,x2-x1)*max(0,y2-y1)
    return inter/max(1e-9,(a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-inter)


def predict_tiled(model, im):
    names = model.names
    # Four edge-anchored crops, no resizing or padding during tiling.
    h,w=im.shape[:2]; th,tw=IMGSZ
    if not (tw<w and th<h and (2*tw-w)/tw>=.15 and (2*th-h)/th>=.15):
        raise ValueError(f'Unsupported image dimensions: {w}x{h}')
    offsets=[(x,y) for y in (0,h-th) for x in (0,w-tw)]
    tiles=[np.ascontiguousarray(im[y:y+th,x:x+tw]) for x,y in offsets]
    results=model.predict(tiles,imgsz=IMGSZ,rect=True,batch=4,half=True,
                          conf=CONF,iou=NMS_IOU,max_det=MAX_DET,device=DEVICE,verbose=False)
    if len(results)!=4: raise RuntimeError('Expected four tile results')
    pred=[]
    capped_tiles=0
    for (x,y),result in zip(offsets,results):
        capped_tiles += int(len(result.boxes) >= MAX_DET)
        for c,b,s in zip(result.boxes.cls.cpu().numpy(),result.boxes.xyxy.cpu().numpy(),result.boxes.conf.cpu().numpy()):
            if float(s) < CONF:
                continue
            box=b.astype(float)+np.array([x,y,x,y])
            box[[0,2]]=np.clip(box[[0,2]],0,w)
            box[[1,3]]=np.clip(box[[1,3]],0,h)
            pred.append((int(c),box,float(s)))
    # Suppress overlapping same-class predictions across the original image.
    kept=[]
    for item in sorted(pred,key=lambda p:-p[2]):
        if not any(item[0]==q[0] and iou(item[1],q[1])>MERGE_IOU for q in kept):
            kept.append(item)
    return kept, capped_tiles


def match(gt,pred):
    g=set(range(len(gt))); p=set(range(len(pred))); pairs=[]
    for same in (True,False):
        gi=sorted(g); pi=sorted(p)
        if not gi or not pi: continue
        scores=np.zeros((len(gi),len(pi)))
        for r,i in enumerate(gi):
            for c,j in enumerate(pi):
                v=iou(gt[i][1],pred[j][1])
                if (gt[i][0]==pred[j][0])==same and v>=MATCH_IOU:
                    scores[r,c]=1+min(len(gi),len(pi))+v
        rr,cc=linear_sum_assignment(-scores)
        for r,c in zip(rr,cc):
            if scores[r,c]>0:
                i,j=gi[r],pi[c]; pairs.append((i,j,same)); g.remove(i); p.remove(j)
    return pairs,g,p


def escaped_classes(gt, pairs):
    # One escape per GT class per image, only if NONE of its labels match.
    # A wrong-class match is a misclassification, not an escape.
    return {c for c, _ in gt} - {gt[i][0] for i, j, same in pairs}


def read_gt(path,w,h,names):
    gt=[]
    for line in path.read_text().splitlines():
        if not line.strip(): continue
        c,x,y,bw,bh=map(float,line.split())
        if c!=int(c) or int(c) not in names or not np.isfinite([x,y,bw,bh]).all() or bw<=0 or bh<=0 or min(x-bw/2,y-bh/2)<-1e-5 or max(x+bw/2,y+bh/2)>1.00001:
            raise ValueError(f'Invalid label: {line}')
        gt.append((int(c),np.array([(x-bw/2)*w,(y-bh/2)*h,(x+bw/2)*w,(y+bh/2)*h])))
    return gt


def draw(im,box,label,color):
    x1,y1,x2,y2=np.round(box).astype(int)
    cv2.rectangle(im,(x1,y1),(x2,y2),color,2)
    cv2.putText(im,label,(max(0,x1),max(18,y1-5)),cv2.FONT_HERSHEY_SIMPLEX,.55,color,2,cv2.LINE_AA)


def write_csv(path,rows,fields):
    with path.open('w',newline='',encoding='utf-8-sig') as f:
        writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader(); writer.writerows(rows)


def duration(seconds):
    return time.strftime('%H:%M:%S', time.gmtime(max(0, seconds)))


CLASSES = 'AB BCE CE CS DB DC DE DL EG EHACM ET FE FL HS IB LNS LP LT MC MF PI RM SB SI SWC TM WS'.split()


def read_csv(path):
    with path.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def count(row, key):
    n = int(row[key])
    if n < 0:
        raise ValueError(f'Negative count: {key}: {n}')
    return n


def export_gt_matrix(root):
    records = read_csv(root / 'class_report.csv')
    stats = {r['class_name']: r for r in records}
    if len(records) != 27 or set(stats) != set(CLASSES):
        raise ValueError('Expected exactly one row for each of the 27 classes.')

    # Diagonal = correctly matched GT boxes. Off-diagonal = wrong-class matches.
    matrix = {a: {b: 0 for b in CLASSES} for a in CLASSES}
    for a in CLASSES:
        matrix[a][a] = count(stats[a], 'tp')
    for r in read_csv(root / 'confusions.csv'):
        a, b = r['actual'], r['predicted']
        if a not in matrix or b not in matrix or a == b:
            raise ValueError(f'Invalid mismatch row: {r}')
        matrix[a][b] += count(r, 'count')

    # Validate every GT count and every incoming wrong-class count before exporting.
    for a in CLASSES:
        s = stats[a]
        matched = sum(matrix[a].values())
        if matched - matrix[a][a] != count(s, 'wrong_class'):
            raise ValueError(f'{a}: wrong-class counts disagree')
        if matched + count(s, 'missed_objects') != count(s, 'gt_objects'):
            raise ValueError(f'{a}: ground-truth counts disagree')
        if sum(matrix[b][a] for b in CLASSES if b != a) != count(s, 'wrong_class_predictions'):
            raise ValueError(f'{a}: incoming mismatch counts disagree')
        if not count(s, 'complete_escape_images') <= count(s, 'class_escape_images') <= min(count(s, 'gt_images'), count(s, 'missed_objects')):
            raise ValueError(f'{a}: escape count exceeds GT image count')

    header = ['Actual / Predicted', *CLASSES, 'Matched pair total', 'Pair accuracy', 'Inspection escapes']
    rows = []
    for a in CLASSES:
        values = [matrix[a][b] for b in CLASSES]
        matched = sum(values)
        rows.append([a, *values, matched, matrix[a][a]/matched if matched else None,
                     count(stats[a], 'class_escape_images')])
    total = sum(sum(matrix[a].values()) for a in CLASSES)
    correct = sum(matrix[a][a] for a in CLASSES)
    escapes = sum(r[-1] for r in rows)
    rows.append(['TOTAL', *[sum(matrix[a][b] for a in CLASSES) for b in CLASSES],
                 total, correct/total if total else None, escapes])

    csv_path = root / 'GT_Confusion_Matrix.csv'
    xlsx_path = root / 'GT_Confusion_Matrix.xlsx'
    with csv_path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for row in rows:
            writer.writerow([*row[:-2], '' if row[-2] is None else f'{row[-2]:.2%}', row[-1]])

    wb = Workbook()
    ws = wb.active
    ws.title = 'Confusion Matrix'
    ws.append(header)
    for row in rows:
        ws.append(row)
    ws.freeze_panes = 'B2'
    ws.column_dimensions['A'].width = 23
    for c in range(2, 29):
        ws.column_dimensions[get_column_letter(c)].width = 12
    for c in range(29, 32):
        ws.column_dimensions[get_column_letter(c)].width = 23
    for cell in ws[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='243B53')
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    ws.row_dimensions[1].height = 32
    for i in range(2, 29):
        ws.cell(i, i).fill = PatternFill('solid', fgColor='D9EAD3')
        ws.cell(i, i).font = Font(bold=True)
        for j in range(2, 29):
            if j != i and ws.cell(i, j).value:
                ws.cell(i, j).fill = PatternFill('solid', fgColor='FCE8D5')
    for i in range(2, 30):
        ws.cell(i, 30).number_format = '0.00%'
    for cell in ws[29]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill('solid', fgColor='E2E8F0')
    wb.save(xlsx_path)
    print('PASS: all 27 classes reconciled with source counts.')
    print(f'GT labels: {sum(count(s, "gt_objects") for s in stats.values()):,}')
    print(f'Correct matches: {correct:,} | Wrong-class matches: {total-correct:,}')
    print(f'Matched pair total: {total:,}')
    print(f'Pair accuracy: {correct/total:.2%}' if total else 'Pair accuracy: N/A')
    print(f'Class-wise inspection escapes: {escapes:,} (one per completely unmatched GT class per image; not unique images)')
    print('Saved:', csv_path, '\nSaved:', xlsx_path)


# ---- Offline matching: same Hungarian algorithm as the previous script. ----
# Cache IoUs once per image. Matrix slicing preserves original prediction order.
# Metrics vector: class escapes, wrong-class matches, unmatched predictions,
# correct matches, complete image escapes, unmatched GT labels.
ESC, WRONG, EXTRA, TP, COMPLETE, MISS = range(6)
METRIC_KEYS = ('classwise_inspection_escapes','wrong_class_objects','unmatched_predictions',
               'correct_objects','complete_escapes','missed_objects')

class Record:
    def __init__(self, image, gt, pred):
        self.image = image
        self.gt = [(int(c), np.asarray(b, dtype=float)) for c,b in gt]
        self.pred = [(int(c), np.asarray(b, dtype=float), float(s)) for c,b,s in pred]
        self.gc = np.asarray([c for c,b in self.gt], dtype=int)
        self.pc = np.asarray([c for c,b,s in self.pred], dtype=int)
        self.conf = np.asarray([s for c,b,s in self.pred], dtype=float)
        self.gclasses = set(self.gc.tolist())
        g = np.asarray([b for c,b in self.gt], dtype=float).reshape(-1,4)
        p = np.asarray([b for c,b,s in self.pred], dtype=float).reshape(-1,4)
        if not (np.isfinite(g).all() and np.isfinite(p).all() and np.isfinite(self.conf).all()):
            raise ValueError(f'Nonfinite coordinates or confidence: {image}')
        inter = np.maximum(0, np.minimum(g[:,None,2:],p[None,:,2:]) -
                              np.maximum(g[:,None,:2],p[None,:,:2])).prod(axis=2)
        ga = (g[:,2:]-g[:,:2]).prod(axis=1)
        pa = (p[:,2:]-p[:,:2]).prod(axis=1)
        self.ious = inter / np.maximum(1e-9,ga[:,None]+pa[None,:]-inter)
        self.same = self.gc[:,None] == self.pc[None,:]
        self.valid = self.ious >= MATCH_IOU

    def mask(self, thresholds):
        return self.conf >= thresholds[self.pc]

    def matching(self, mask):
        gi = np.arange(len(self.gc),dtype=int)
        pi = np.flatnonzero(mask)
        pairs = []
        for same in (True, False):
            if not len(gi) or not len(pi): break
            ix = np.ix_(gi,pi)
            good = self.valid[ix] & (self.same[ix] == same)
            if not good.any(): continue
            scores = np.where(good,1+min(len(gi),len(pi))+self.ious[ix],0.)
            rr,cc = linear_sum_assignment(-scores)
            keep = scores[rr,cc] > 0
            rr,cc = rr[keep],cc[keep]
            pairs.extend((int(gi[r]),int(pi[c]),same) for r,c in zip(rr,cc))
            gi = np.delete(gi,rr); pi = np.delete(pi,cc)
        return pairs,gi,pi

    def metrics(self, mask):
        pairs,miss,extra = self.matching(mask)
        escaped = escaped_classes(self.gt,pairs)
        tp = sum(int(same) for _,_,same in pairs)
        return np.asarray([len(escaped),len(pairs)-tp,len(extra),tp,
                           int(bool(self.gt) and not mask.any()),len(miss)],dtype=np.int64)

    def json(self):
        return dict(image=self.image, gt=[[c,b.tolist()] for c,b in self.gt],
                    predictions=[[c,b.tolist(),s] for c,b,s in self.pred])


def pct(a,b):
    return 100*a/b if b else None


def metric_dict(v):
    return {k:int(x) for k,x in zip(METRIC_KEYS,v)}


def sweep_class(records, affected, c, thresholds, masks, values, total):
    """Evaluate ALL 95 candidates, with other classes held fixed.
    Only recompute affected images. Equal prediction masks share one evaluation.
    Difference array accumulates deltas across consecutive threshold intervals.
    """
    delta = np.zeros((len(GRID)+1,len(METRIC_KEYS)),dtype=np.int64)
    for i in affected:
        r=records[i]
        own=np.flatnonzero(r.pc==c)
        # Searchsorted tells us how many scores survive each threshold.
        scores=r.conf[own]
        order=np.argsort(scores,kind='stable')
        sorted_own=own[order]
        cut=np.searchsorted(scores[order],GRID,side='left')
        boundaries=np.r_[0,np.flatnonzero(np.diff(cut))+1,len(GRID)]
        fixed=masks[i].copy(); fixed[own]=False
        for a,b in zip(boundaries[:-1],boundaries[1:]):
            trial=fixed.copy(); trial[sorted_own[cut[a]:]]=True
            v=values[i] if np.array_equal(trial,masks[i]) else r.metrics(trial)
            diff=v-values[i]
            delta[a]+=diff; delta[b]-=diff
    return total + np.cumsum(delta[:-1],axis=0)


def select_candidate(candidates,current):
    """Conservative, explicit policy. Never increase escapes or wrong matches,
    never decrease correct matches or worsen complete escapes, at each step.
    Among eligible candidates: minimize class escapes, wrong matches, extras;
    prefer more correct matches, fewer complete escapes, then higher threshold.
    Current threshold is on grid, so at least one candidate is always feasible.
    This is not a guarantee of production overkill or a global optimum.
    """
    eligible=( (candidates[:,ESC]<=current[ESC]) &
               (candidates[:,WRONG]<=current[WRONG]) &
               (candidates[:,TP]>=current[TP]) &
               (candidates[:,COMPLETE]<=current[COMPLETE]) )
    ix=np.flatnonzero(eligible)
    if not len(ix): raise RuntimeError('No eligible candidate, baseline must be feasible')
    best=min(ix,key=lambda j:(candidates[j,ESC],candidates[j,WRONG],candidates[j,EXTRA],
                              -candidates[j,TP],candidates[j,COMPLETE],-GRID[j]))
    return int(best),eligible


def optimize(records,baseline,names,log,passes=MAX_SWEEP_PASSES):
    thresholds=baseline.copy()
    masks=[r.mask(thresholds) for r in records]
    values=np.asarray([r.metrics(m) for r,m in zip(records,masks)],dtype=np.int64)
    total=values.sum(axis=0)
    # List images with cached predictions for each class, not only GT images.
    affected=[[] for _ in names]
    for i,r in enumerate(records):
        for c in np.unique(r.pc): affected[int(c)].append(i)
    log.info('Baseline: %s',metric_dict(total))
    analysis=[]; changes=[]; start=time.perf_counter()
    steps=passes*len(names)
    for pass_no in range(1,passes+1):
        changed=False
        # Start with the classes already identified as high-priority.
        order=sorted(names,key=lambda c: (names[c] not in CLASS_CONF, names[c] != 'DE', c))
        for k,c in enumerate(order,1):
            before=total.copy(); old=float(thresholds[c]); t=time.perf_counter()
            candidates=sweep_class(records,affected[c],c,thresholds,masks,values,total)
            current_index=int(round(old*100))-1
            if not np.array_equal(candidates[current_index],total):
                raise RuntimeError(f'Cached sweep disagrees with current results: {names[c]}')
            best,eligible=select_candidate(candidates,total)
            new=float(GRID[best]); thresholds[c]=new
            for j,v in enumerate(candidates):
                analysis.append(dict(sweep=pass_no,class_name=names[c],confidence=float(GRID[j]),
                                     eligible=bool(eligible[j]),selected=(j==best),**metric_dict(v),
                                     pair_accuracy_pct=pct(int(v[TP]),int(v[TP]+v[WRONG]))))
            if new != old:
                changed=True
                for i in affected[c]:
                    m=records[i].mask(thresholds)
                    if not np.array_equal(m,masks[i]):
                        masks[i]=m; values[i]=records[i].metrics(m)
                total=values.sum(axis=0)
            if not np.array_equal(total,candidates[best]):
                raise RuntimeError(f'Selected candidate disagrees with exact evaluation: {names[c]}')
            elapsed=time.perf_counter()-start; done=(pass_no-1)*len(names)+k
            changes.append(dict(sweep=pass_no,class_name=names[c],old_conf=old,new_conf=new,
                                seconds=time.perf_counter()-t,**metric_dict(total)))
            log.info('Sweep %d/%d | %d/%d %s %.2f -> %.2f | escapes %d -> %d | wrong %d -> %d | extra %d -> %d | %.1fs | elapsed=%s | ETA<=%s',
                     pass_no,passes,k,len(names),names[c],old,new,before[ESC],total[ESC],before[WRONG],total[WRONG],before[EXTRA],total[EXTRA],time.perf_counter()-t,duration(elapsed),duration(elapsed/done*(steps-done)))
        if not changed:
            log.info('No threshold changed in sweep %d; stopping.',pass_no); break
    return thresholds,analysis,changes,total


def evaluate(records,thresholds,names,out):
    """Rebuild exact per-class reports for the full threshold vector."""
    out.mkdir(parents=True,exist_ok=True)
    stats={c:Counter() for c in names}; totals=Counter(); confusion=Counter()
    rows=[]; escape_rows=[]
    for r in records:
        mask=r.mask(thresholds); pairs,miss,extra=r.matching(mask)
        good=[(i,j) for i,j,s in pairs if s]; wrong=[(i,j) for i,j,s in pairs if not s]
        escaped=escaped_classes(r.gt,pairs)
        complete=bool(r.gt) and not mask.any(); alarm=not r.gt and mask.any()
        totals.update(images=1,defective_images=int(bool(r.gt)),negative_images=int(not r.gt),
                      rejected_defective_images=int(bool(r.gt) and mask.any()),complete_escapes=int(complete),
                      negative_alarms=int(alarm),misclassified_images=int(bool(wrong)),gt_objects=len(r.gt),
                      correct_objects=len(good),missed_objects=len(miss),wrong_class_objects=len(wrong),
                      unmatched_predictions=len(extra),classwise_inspection_escapes=len(escaped),
                      images_with_class_escape=int(bool(escaped)))
        for c in r.gclasses:
            stats[c].update(gt_images=1,class_escape_images=int(c in escaped),complete_escape_images=int(complete),
                            correct_class_images=int(any(r.gc[i]==c for i,j in good)),
                            misclassified_images=int(any(r.gc[i]==c for i,j in wrong)))
        for c in r.gc: stats[int(c)]['gt_objects']+=1
        for c in r.pc[mask]: stats[int(c)]['predictions']+=1
        for i,j in good: stats[int(r.gc[i])]['tp']+=1
        for i,j in wrong:
            a,b=int(r.gc[i]),int(r.pc[j]); stats[a]['wrong_class']+=1
            stats[b]['wrong_class_predictions']+=1; confusion[a,b]+=1
        for i in miss: stats[int(r.gc[i])]['missed_objects']+=1
        for j in extra: stats[int(r.pc[j])]['unmatched_predictions']+=1
        for c in sorted(escaped): escape_rows.append(dict(image=r.image,class_name=names[c]))
        rows.append(dict(image=r.image,gt=len(r.gt),predictions=int(mask.sum()),correct=len(good),
                         missed=len(miss),misclassified=len(wrong),unmatched=len(extra),
                         complete_escape=int(complete),negative_alarm=int(alarm),classwise_escapes=len(escaped)))
    keys=('gt_images','gt_objects','predictions','tp','missed_objects','wrong_class','wrong_class_predictions',
          'unmatched_predictions','complete_escape_images','class_escape_images','misclassified_images','correct_class_images')
    report=[]
    for c,s in stats.items():
        report.append(dict(class_name=names[c],confidence=float(thresholds[c]),**{k:s[k] for k in keys},
                           inspection_detectability_pct=pct(s['gt_images']-s['complete_escape_images'],s['gt_images']),
                           correct_class_image_pct=pct(s['correct_class_images'],s['gt_images']),
                           class_escape_rate_pct=pct(s['class_escape_images'],s['gt_images']),
                           annotation_precision_pct=pct(s['tp'],s['predictions']),recall_pct=pct(s['tp'],s['gt_objects'])))
        assert s['gt_objects']==s['tp']+s['wrong_class']+s['missed_objects']
        assert s['predictions']==s['tp']+s['wrong_class_predictions']+s['unmatched_predictions']
    assert totals['classwise_inspection_escapes']==len(escape_rows)
    assert totals['gt_objects']==totals['correct_objects']+totals['wrong_class_objects']+totals['missed_objects']
    summary=dict(totals)
    summary.update(matched_pair_total=totals['correct_objects']+totals['wrong_class_objects'],
                   pair_accuracy_pct=pct(totals['correct_objects'],totals['correct_objects']+totals['wrong_class_objects']),
                   recall_pct=pct(totals['correct_objects'],totals['gt_objects']),
                   inspection_detectability_pct=pct(totals['rejected_defective_images'],totals['defective_images']),
                   confirmed_overkill_images='UNVERIFIED',overkill_rate_pct='UNVERIFIED',errors=0)
    write_csv(out/'class_report.csv',report,list(report[0]))
    write_csv(out/'image_report.csv',rows,list(rows[0]))
    write_csv(out/'confusions.csv',[dict(actual=names[a],predicted=names[b],count=n) for (a,b),n in confusion.items()],['actual','predicted','count'])
    write_csv(out/'class_escape_details.csv',escape_rows,['image','class_name'])
    write_csv(out/'errors.csv',[],['image','error'])
    write_csv(out/'summary.csv',[dict(metric=k,value=v) for k,v in summary.items()],['metric','value'])
    export_gt_matrix(out)
    return report,summary


def sha256(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)
    return h.hexdigest()


def cache_settings():
    return dict(model=str(MODEL),images=str(IMAGES),labels=str(LABELS),inference_conf=CONF,
                tile_hw=list(IMGSZ),tile_nms=NMS_IOU,merge_nms=MERGE_IOU,max_det=MAX_DET,
                half=True,rect=True,batch=4,duplicates='retained to match previous evaluation')


def progress(log,k,n,start):
    elapsed=time.perf_counter()-start; rate=k/max(elapsed,1e-9)
    log.info('Inference %d/%d (%.2f%%) | elapsed=%s | ETA=%s | %.2f images/s',
             k,n,100*k/n,duration(elapsed),duration((n-k)/max(rate,1e-9)),rate)


def collect(out,log,limit):
    from ultralytics import YOLO
    root=Path(IMAGES); labels=Path(LABELS)
    if not root.is_dir() or not labels.is_dir() or not Path(MODEL).is_file():
        raise FileNotFoundError('Check MODEL, IMAGES and LABELS paths in CONFIG')
    files=sorted(p for p in root.rglob('*') if p.suffix.lower() in {'.jpg','.jpeg','.png','.bmp','.tif','.tiff'})
    if not files: raise RuntimeError('No images found')
    if EXPECTED_IMAGES is not None and len(files)!=EXPECTED_IMAGES:
        raise RuntimeError(f'Expected {EXPECTED_IMAGES} images but found {len(files)}. Check dataset or set EXPECTED_IMAGES.')
    if limit: files=files[:limit]
    model=YOLO(MODEL); names=dict(enumerate(model.names)) if isinstance(model.names,list) else {int(k):v for k,v in model.names.items()}
    if names!={i:c for i,c in enumerate(CLASSES)}: raise ValueError('Unexpected model class mapping')
    ckpt=getattr(model,'ckpt',None) or {}; raw_epoch=ckpt.get('epoch')
    epoch=raw_epoch+1 if isinstance(raw_epoch,int) and raw_epoch>=0 else None
    log.info('Loaded %s | checkpoint epoch=%s (None means unavailable)',MODEL,epoch)
    if epoch is not None and epoch!=64: log.warning('Checkpoint metadata does not identify epoch 64; verify weights.')
    meta=dict(settings=cache_settings(),model_sha256=sha256(MODEL),checkpoint_epoch=epoch,
              names=names,images=len(files),benchmark=bool(limit),complete=False)
    (out/'cache_manifest.json').write_text(json.dumps(meta,indent=2),encoding='utf-8')
    records=[]; timings=[]; errors=[]; capped=0; start=time.perf_counter()
    with (out/'predictions.jsonl').open('w',encoding='utf-8') as f:
        for k,path in enumerate(files,1):
            began=time.perf_counter(); rel=path.relative_to(root)
            try:
                t=time.perf_counter(); im=cv2.imread(str(path),cv2.IMREAD_COLOR)
                if im is None: raise ValueError('Unreadable image')
                read_ms=(time.perf_counter()-t)*1000
                t=time.perf_counter(); gt=read_gt(labels/rel.with_suffix('.txt'),im.shape[1],im.shape[0],names)
                label_ms=(time.perf_counter()-t)*1000
                t=time.perf_counter(); pred,cap=predict_tiled(model,im); predict_ms=(time.perf_counter()-t)*1000
                capped+=cap; r=Record(str(rel),gt,pred); records.append(r)
                f.write(json.dumps(r.json(),separators=(',',':'))+'\n')
                timings.append(dict(image=str(rel),read_ms=read_ms,label_ms=label_ms,tiled_predict_ms=predict_ms,
                                    total_ms=(time.perf_counter()-began)*1000,capped_tiles=cap))
            except Exception as e:
                errors.append(dict(image=str(rel),error=str(e))); log.exception('Failed image: %s',rel)
            if k%LOG_EVERY==0 or k==len(files):
                f.flush(); progress(log,k,len(files),start)
    write_csv(out/'errors.csv',errors,['image','error'])
    write_csv(out/'timing.csv',timings,['image','read_ms','label_ms','tiled_predict_ms','total_ms','capped_tiles'])
    elapsed=time.perf_counter()-start
    summary=dict(discovered_images=len(files),successful_images=len(records),failed_images=len(errors),
                 loop_seconds=elapsed,successful_images_per_second=len(records)/max(elapsed,1e-9),capped_tiles=capped)
    for field in ('read_ms','label_ms','tiled_predict_ms','total_ms'):
        v=[r[field] for r in timings]
        if v: summary['mean_'+field]=float(np.mean(v)); summary['p95_'+field]=float(np.percentile(v,95))
    write_csv(out/'timing_summary.csv',[dict(metric=k,value=v) for k,v in summary.items()],['metric','value'])
    log.info('Inference timing: %s',summary)
    if errors or len(records)!=len(files): raise RuntimeError('Incomplete cache; optimization stopped. See errors.csv')
    meta.update(complete=True,capped_tiles=capped,cache_sha256=sha256(out/'predictions.jsonl'))
    (out/'cache_manifest.json').write_text(json.dumps(meta,indent=2),encoding='utf-8')
    if capped: log.warning('%d tiles hit max_det=%d; threshold sweep is limited to retained predictions.',capped,MAX_DET)
    del model
    return records,names,meta


def reuse(source,log):
    source=Path(source); meta=json.loads((source/'cache_manifest.json').read_text(encoding='utf-8'))
    if not meta.get('complete'): raise RuntimeError('Cache was not completed successfully')
    if meta['settings']!=cache_settings(): raise RuntimeError('Cache configuration differs from current inference settings')
    if sha256(source/'predictions.jsonl')!=meta['cache_sha256']: raise RuntimeError('Cache checksum mismatch')
    names={int(k):v for k,v in meta['names'].items()}
    if names!={i:c for i,c in enumerate(CLASSES)}: raise RuntimeError('Cache class mapping mismatch')
    if Path(MODEL).is_file() and sha256(MODEL)!=meta['model_sha256']: raise RuntimeError('Weight file changed since cache was generated')
    records=[]
    with (source/'predictions.jsonl').open(encoding='utf-8') as f:
        for line in f:
            r=json.loads(line); records.append(Record(r['image'],r['gt'],r['predictions']))
    if len(records)!=meta['images'] or len({r.image for r in records})!=len(records): raise RuntimeError('Cache image count mismatch')
    log.info('Loaded %d cached images from %s; no GPU inference.',len(records),source)
    return records,names,meta


def sheet(wb,title,rows,headers=None):
    ws=wb.create_sheet(title)
    headers=headers or list(rows[0]); ws.append(headers)
    for r in rows: ws.append([r.get(k) for k in headers])
    ws.freeze_panes='B2'; ws.auto_filter.ref=ws.dimensions
    for i,k in enumerate(headers,1):
        ws.column_dimensions[get_column_letter(i)].width=min(42,max(13,len(k)+2))
    for c in ws[1]:
        c.font=Font(bold=True,color='FFFFFF'); c.fill=PatternFill('solid',fgColor='243B53'); c.alignment=Alignment(wrap_text=True,vertical='center')
    ws.row_dimensions[1].height=32
    return ws


def final_reports(out,names,baseline,optimized,base_report,base_summary,opt_report,opt_summary,analysis,changes,meta):
    b={r['class_name']:r for r in base_report}; o={r['class_name']:r for r in opt_report}; comparison=[]
    for c,name in names.items():
        row=dict(class_name=name,baseline_conf=float(baseline[c]),optimized_conf=float(optimized[c]),
                 gt_labels=b[name]['gt_objects'],gt_images=b[name]['gt_images'])
        for key in ('tp','wrong_class','missed_objects','class_escape_images','unmatched_predictions','recall_pct','annotation_precision_pct'):
            row['baseline_'+key]=b[name][key]; row['optimized_'+key]=o[name][key]
        comparison.append(row)
    overall=[dict(metric=k,baseline=v,optimized=opt_summary.get(k)) for k,v in base_summary.items()]
    write_csv(out/'Threshold_Comparison.csv',comparison,list(comparison[0]))
    write_csv(out/'Threshold_Sweep.csv',analysis,list(analysis[0]))
    write_csv(out/'Optimization_Progress.csv',changes,list(changes[0]))
    write_csv(out/'Overall_Comparison.csv',overall,['metric','baseline','optimized'])
    chosen={names[c]:float(optimized[c]) for c in names}
    (out/'Optimized_Thresholds.json').write_text(json.dumps(dict(default_conf=DEFAULT_CONF,class_conf=chosen,
        inference_conf=min(chosen.values()),model=MODEL,model_sha256=meta['model_sha256'],match_iou=MATCH_IOU,
        merge_iou=MERGE_IOU,nms_iou=NMS_IOU,provisional=True,actual_overkill='UNVERIFIED'),indent=2),encoding='utf-8')
    wb=Workbook(); wb.remove(wb.active)
    sheet(wb,'Class comparison',comparison); sheet(wb,'Overall comparison',overall)
    sheet(wb,'Threshold sweep',analysis); sheet(wb,'Optimization progress',changes)
    notes=[dict(item='Calibration',description='Provisional: current dataset is the existing test set, not an independent holdout. Use separate validation and final test data.'),
           dict(item='Selection rule',description='Each coordinate change cannot increase global class escapes, wrong matches or complete image escapes, or decrease correct matches. Among eligible candidates: minimize class escapes, wrong matches, unmatched predictions; prefer more correct matches then fewer complete escapes then higher confidence.'),
           dict(item='Sweep scope',description='All 95 thresholds per class, with other classes fixed at their current values. Up to two coordinate passes, not exhaustive combinations or a guaranteed global optimum.'),
           dict(item='Escape definition',description='One per GT class per image with no matched box of that actual class (correct or wrong-class match). Matched pairs count labels, not images.'),
           dict(item='Overkill',description='Unmatched predictions are a proxy, not verified false rejection of good lenses.'),
           dict(item='Prediction limits',description=f'Post-NMS cache at 0.01, per-tile max_det={MAX_DET}, capped tiles={meta.get("capped_tiles",0)}. Fixed IoUs. Higher-threshold filtering is offline.'),
           dict(item='Duplicate GT',description='Original label rows retained, including exact duplicate annotations, as in the previous evaluation.'),
           dict(item='Benchmark',description=str(meta.get('benchmark',False))),
           dict(item='Checkpoint epoch metadata',description=str(meta.get('checkpoint_epoch')))]
    ws=sheet(wb,'Definitions',notes); ws.column_dimensions['B'].width=110
    for row in ws.iter_rows(min_row=2):
        row[1].alignment=Alignment(wrap_text=True,vertical='top'); ws.row_dimensions[row[0].row].height=48
    wb.save(out/'Classwise_Threshold_Analysis.xlsx')
    print('\nCopy these thresholds into your evaluation config:')
    print('CLASS_CONF = '+repr(chosen))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--limit',type=int,default=0,help='Small benchmark, e.g. 100; not final calibration')
    parser.add_argument('--reuse-cache',type=Path,help='Completed run folder containing predictions.jsonl and cache_manifest.json; skip GPU inference')
    parser.add_argument('--passes',type=int,default=MAX_SWEEP_PASSES,help='Maximum coordinate sweep passes')
    args=parser.parse_args()
    if args.limit<0 or args.passes<1 or (args.limit and args.reuse_cache): parser.error('Invalid limit/passes or limit with cache')
    out=Path(OUTPUT)/('threshold_optimization_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    out.mkdir(parents=True,exist_ok=False)
    logging.basicConfig(level=logging.INFO,format='%(asctime)s | %(levelname)s | %(message)s',
                        handlers=[logging.FileHandler(out/'run.log',encoding='utf-8'),logging.StreamHandler()],force=True)
    log=logging.getLogger('threshold_optimization'); started=time.perf_counter()
    log.info('Output=%s | model=%s | confidence grid=0.01..0.95 | passes=%d',out,MODEL,args.passes)
    log.warning('Calibration on existing test data is exploratory; independent holdout and good-lens validation are required.')
    records,names,meta=reuse(args.reuse_cache,log) if args.reuse_cache else collect(out,log,args.limit)
    (out/'settings.json').write_text(json.dumps(dict(**cache_settings(),match_iou=MATCH_IOU,baseline_default=DEFAULT_CONF,
        baseline_overrides=CLASS_CONF,grid=GRID.tolist(),passes=args.passes,cache_source=str(args.reuse_cache or out),
        checkpoint_epoch=meta.get('checkpoint_epoch'),benchmark=meta.get('benchmark')),indent=2),encoding='utf-8')
    baseline=np.asarray([CLASS_CONF.get(names[c],DEFAULT_CONF) for c in range(len(names))],dtype=float)
    if any(not np.any(GRID==v) for v in baseline): raise ValueError('Baseline threshold not on sweep grid')
    t=time.perf_counter(); base_report,base_summary=evaluate(records,baseline,names,out/'Baseline')
    log.info('Baseline reports: %s',base_summary)
    optimized,analysis,changes,expected=optimize(records,baseline,names,log,args.passes)
    opt_report,opt_summary=evaluate(records,optimized,names,out/'Optimized')
    assert np.array_equal(expected,np.array([opt_summary[k] for k in METRIC_KEYS],dtype=np.int64))
    final_reports(out,names,baseline,optimized,base_report,base_summary,opt_report,opt_summary,analysis,changes,meta)
    log.info('Optimized reports: %s',opt_summary)
    log.info('Offline evaluation and optimization=%s | total elapsed=%s | output=%s',duration(time.perf_counter()-t),duration(time.perf_counter()-started),out)
    if meta.get('benchmark'): log.warning('BENCHMARK ONLY: do not deploy thresholds from this subset.')

if __name__=='__main__': main()
