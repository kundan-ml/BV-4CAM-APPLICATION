/* Small, deterministic result-view regression check; no backend/model required. */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const {createRequire}=require('node:module');
const ts=require('typescript');
const React=require('react');
const {renderToStaticMarkup}=require('react-dom/server');
const source=path.resolve(__dirname,'../src/components/InspectionStageResults.tsx');
const compiled=ts.transpileModule(fs.readFileSync(source,'utf8'),{
  compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,esModuleInterop:true,target:ts.ScriptTarget.ES2020},
}).outputText;
const nativeRequire=createRequire(source);
const displaySource=path.resolve(__dirname,'../src/lib/inspection-display.ts');
const display={exports:{}};
vm.runInNewContext(ts.transpileModule(fs.readFileSync(displaySource,'utf8'),{
  compilerOptions:{module:ts.ModuleKind.CommonJS},
}).outputText,{exports:display.exports});
const exportsObject={};
vm.runInNewContext(compiled,{
  exports:exportsObject,
  require:name=>name.endsWith('.css')?{}:name==='@/lib/inspection-display'?display.exports:nativeRequire(name),
});
const {readInspectionStages,InspectionStageResults,InspectionStageResultsButton}=exportsObject;
const make=(measurements,engine='ordered-inspection-pipeline')=>({
  dataset_id:'fixture',sample_id:'one',position:1,wt_index:1,category:'fixture',status:'NOK',defects:[],created_at:'2026-12-04T00:00:00Z',
  channels:[{channel:'h',image_path:'fixture',status:'NOK',defects:[],measurements,engine,elapsed_ms:20}],
});
const filterResult=make({
  pipeline_order:'detection,classification,rule-based',pipeline_execution:'filter',pipeline_executed:'detection',pipeline_skipped:'classification,rule-based',
  detection_execution:'executed',detection_status:'NOK',detection_ms:13.5,detection_queue_ms:1.2,detection_findings:2,
  detection_model:'C:\\private\\detector.pt',detection_configuration_sha256:'a'.repeat(64),
  classification_execution:'skipped',classification_status:'OK',classification_ms:0,
  classification_skip_reason:'Stopped after detection returned NOK',classification_configured_model:'classifier.keras',
});
filterResult.defects=[{name:'ML:Accepted',tolerance:'IT'},{name:'ML:Rejected',tolerance:'AT'}];
const filtered=readInspectionStages(filterResult);
assert.equal(filtered.stages[0].findings,1);
assert.equal(filtered.mode,'filter');
assert.equal(filtered.stages.length,3);
assert.equal(filtered.stages[0].model,'detector.pt');
assert.equal(filtered.stages[0].elapsedMs,13.5);
assert.equal(filtered.stages[1].status,undefined);
assert.equal(filtered.stages[1].elapsedMs,undefined);
assert.equal(filtered.stages[2].execution,'skipped');
const html=renderToStaticMarkup(React.createElement(InspectionStageResults,{result:filterResult,compact:true}));
assert.match(html,/Stop on NOK/);
assert.match(html,/Skipped/);
assert.match(html,/detector.pt/);
assert.doesNotMatch(html,/private/);
assert.match(html,/not model-file checksums/);
const actionHtml=renderToStaticMarkup(React.createElement(InspectionStageResultsButton,{result:filterResult}));
assert.match(actionHtml,/Open inspection model results and timings/);
assert.match(actionHtml,/<dialog/);
assert.match(actionHtml,/Close model results/);
const legacy=readInspectionStages(make({rule_based_status:'OK',ml_status:'NOK',ml_model:'detector.pt',rule_based_ms:10,ml_engine_ms:15},'combined-rule-ml'));
assert.equal(legacy.ordered,false);
assert.equal(legacy.mode,'legacy');
assert.equal(legacy.stages[0].model,undefined);
assert.equal(legacy.stages[1].model,'detector.pt');
assert.equal(readInspectionStages(undefined),null);
assert.equal(readInspectionStages(make({pipeline_order:'__proto__,constructor'})),null);
assert.equal(readInspectionStages(make({})),null);
assert.equal(readInspectionStages(make({ml_model:'detector.pt'},'yolov8-epoch26')).stages[0].status,'NOK');
process.stdout.write('PASS: pipeline results, skipped stages, traceability, legacy results and safe filenames\n');
