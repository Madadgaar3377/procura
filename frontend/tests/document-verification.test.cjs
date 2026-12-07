// Public document verification: code handling, bilingual copy, result states, privacy and SEO rules.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const {createRequire}=require('node:module');
const React=require('react');
const {renderToStaticMarkup}=require('react-dom/server');
const ts=require('typescript');

const root=path.resolve(__dirname,'..');
function compile(filename,dependencies={}){
 const exports={};const localRequire=createRequire(filename);
 const source=ts.transpileModule(fs.readFileSync(filename,'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022,jsx:ts.JsxEmit.ReactJSX,esModuleInterop:true}}).outputText;
 vm.runInNewContext(source,{exports,require:name=>dependencies[name]||localRequire(name),Intl,Date,Array,Uint8Array,URL,TextEncoder,crypto:globalThis.crypto,decodeURIComponent,console});
 return exports;
}
const model=compile(path.join(root,'features/verification/model.ts'));
const view=compile(path.join(root,'features/verification/verify.tsx'),{
 './model':model,'./verify.module.css':{__esModule:true,default:new Proxy({},{get:(_,name)=>name})},
 'next/navigation':{useRouter:()=>({push(){}})},'@/lib/api/client':{apiUrl:route=>`https://api.test/${route}`},
});
const CODE='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
const result=(overrides={})=>({status:'valid',document_type:'quotation',public_reference:'QT-GULF-0001',verification_code:model.displayCode(CODE),
 issued_at:'2026-11-01T10:00:00Z',revision:2,issuing_platform:'Procumaterial',revoked_at:null,superseded_at:null,integrity_check_available:true,...overrides});
const render=(lookup,locale='en')=>renderToStaticMarkup(React.createElement(view.Result,{lookup,locale,onRetry(){}}));

test('codes are normalized from typed text, look-alike digits and pasted links',()=>{
 assert.equal(model.normalizeCode(CODE),CODE);
 assert.equal(model.normalizeCode(model.displayCode(CODE).toLowerCase()),CODE);
 assert.equal(model.normalizeCode(' abcd efgh ijkl mnop qrst uvwx yz23 4567 '),CODE);
 assert.equal(model.normalizeCode(CODE.replace('O','0').replace('I','1')),CODE);
 assert.equal(model.normalizeCode(`https://procumaterial.com/verify/${CODE}?lang=ar`),CODE);
 for(const bad of ['','abc',CODE.slice(1),CODE+'A','../../etc/passwd','<script>','9'.repeat(32),'x'.repeat(400)])assert.equal(model.normalizeCode(bad),null,bad);
 assert.equal(model.displayCode(CODE),'ABCD-EFGH-IJKL-MNOP-QRST-UVWX-YZ23-4567');
});

test('PDF fingerprints are computed locally with Web Crypto',async()=>{
 const hash=await model.sha256Hex(new Blob([new TextEncoder().encode('%PDF-1.4 test')]));
 assert.equal(hash,require('node:crypto').createHash('sha256').update('%PDF-1.4 test').digest('hex'));
});

test('English and Arabic copy cover the same messages',()=>{
 const keys=value=>value&&typeof value==='object'&&!Array.isArray(value)?Object.fromEntries(Object.entries(value).map(([k,v])=>[k,keys(v)])):typeof value;
 assert.deepEqual(keys(model.copy.ar),keys(model.copy.en));
 assert.match(model.copy.ar.title,/[؀-ۿ]/);
});

test('result states: authentic, superseded, revoked, not found, error and loading',()=>{
 let html=render({kind:'found',data:result(),code:CODE});
 assert.match(html,/Authentic document reference/);assert.match(html,/QT-GULF-0001/);assert.match(html,/ABCD-EFGH/);
 assert.match(html,/Quotation/);assert.match(html,/Check PDF integrity/);assert.match(html,/never leaves this device/);
 assert.match(html,/does not prove that every detail/,'a valid code is not presented as proof of the whole PDF');
 html=render({kind:'found',data:result({status:'superseded',superseded_at:'2026-11-05T10:00:00Z'}),code:CODE});
 assert.match(html,/Superseded revision/);assert.match(html,/newer revision/);
 html=render({kind:'found',data:result({status:'revoked',revoked_at:'2026-11-06T10:00:00Z'}),code:CODE});
 assert.match(html,/Revoked document/);assert.match(html,/Do not rely on it/);assert.match(html,/Revoked on/);
 html=render({kind:'found',data:result({integrity_check_available:false}),code:CODE});
 assert.match(html,/before PDF fingerprints were recorded/);assert.doesNotMatch(html,/Select PDF/);
 assert.match(render({kind:'not_found'}),/No matching document/);
 assert.match(render({kind:'error',message:'Too many checks',code:CODE}),/Too many checks[\s\S]*Try again/);
 assert.match(render({kind:'loading'}),/aria-busy="true"/);
 assert.equal(render({kind:'idle'}),'');
});

test('Arabic results are translated and keep codes left-to-right',()=>{
 const html=render({kind:'found',data:result(),code:CODE},'ar');
 assert.ok(html.includes(model.copy.ar.statusTitle.valid));assert.ok(html.includes(model.copy.ar.types.quotation));
 assert.match(html,/dir="ltr"[^>]*>ABCD-EFGH/);
});

test('the manual verification form renders with an accessible code field',()=>{
 const html=renderToStaticMarkup(React.createElement(view.DocumentVerification,{locale:'en'}));
 assert.match(html,/<h1>Verify a document<\/h1>/);assert.match(html,/Verify document/);assert.match(html,/Privacy protected/);
 assert.match(html,/<label[^>]*>Verification code<\/label>/);assert.match(html,/aria-describedby=/);
 const auto=renderToStaticMarkup(React.createElement(view.DocumentVerification,{locale:'ar',initialCode:CODE}));
 assert.match(auto,/aria-busy="true"/,'a code link starts verifying immediately');assert.ok(auto.includes(model.copy.ar.title));
});

test('public footer links to /verify and individual results are not indexed',()=>{
 for(const file of ['features/marketing/footer.tsx','features/marketing/chrome.tsx'])assert.match(fs.readFileSync(path.join(root,file),'utf8'),/'\/verify'/);
 for(const file of ['features/marketing/copy.ts','features/marketing/chrome-copy.ts']){
  const source=fs.readFileSync(path.join(root,file),'utf8');assert.match(source,/'Verify a Document'/);assert.match(source,/'التحقق من مستند'/);
 }
 assert.match(fs.readFileSync(path.join(root,'app/robots.ts'),'utf8'),/'\/verify\/'/);
 const shell=fs.readFileSync(path.join(root,'features/verification/page-shell.tsx'),'utf8');
 assert.match(shell,/index: false, follow: false/);
 assert.match(fs.readFileSync(path.join(root,'proxy.ts'),'utf8'),/X-Robots-Tag', 'noindex/);
 assert.match(fs.readFileSync(path.join(root,'app/verify/[verificationCode]/page.tsx'),'utf8'),/force-dynamic/);
});

test('the browser sends only a fingerprint, never the PDF, and no credentials',()=>{
 const source=fs.readFileSync(path.join(root,'features/verification/verify.tsx'),'utf8');
 assert.match(source,/JSON\.stringify\(\{ sha256: hash \}\)/);
 assert.doesNotMatch(source,/FormData|body: file|readAsDataURL/);
 assert.match(source,/credentials: 'omit'/);
});
