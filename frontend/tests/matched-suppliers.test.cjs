const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const {createRequire}=require('node:module');
const React=require('react');
const {renderToStaticMarkup}=require('react-dom/server');
const ts=require('typescript');

function compile(filename, dependencies){
 const exports={}; const localRequire=createRequire(filename);
 const source=ts.transpileModule(fs.readFileSync(filename,'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022,jsx:ts.JsxEmit.ReactJSX,esModuleInterop:true}}).outputText;
 vm.runInNewContext(source,{exports,require:name=>dependencies[name]||localRequire(name),URL,URLSearchParams,Date,Intl,Set,Map,Object,Number,Math,Array,String,console});
 return exports;
}
const rfqsDir=path.resolve(__dirname,'../features/rfqs');
const model=compile(path.join(rfqsDir,'matching-model.ts'),{});
const copy=compile(path.join(rfqsDir,'matching-copy.ts'),{});
const fixture={matches:[
 {id:'m1',supplier_org_id:'s1',supplier_name:'Acme Materials',status:'eligible',verification_status:'verified',service_coverage_status:'covered',match_strength:'exact',match_levels:['exact material'],matched_categories:['Cables'],covered_items:['Copper cable'],matched_item_count:2,
  matched_items:[{item_id:'it1',description:'Copper cable 4mm',match_level:'exact material',discipline:'Electrical',main_category:'Electrical',subcategory:'Cables'},{item_id:'it2',description:'Cable tray',match_level:'product family',discipline:'Electrical',main_category:'Electrical',subcategory:'Trays'}],
  item_matches:[{item_id:'it1',line_number:1,rfq_description:'Copper cable 4mm',match_type:'exact_product',match_label:'Exact Product Match',supplier_product:'Copper Cable 4 mm',evidence_source:'supplier product list',category:'Cables',location:'covered',brand:'not_requested',availability_confirmed:true},
   {item_id:'it2',line_number:2,rfq_description:'Cable tray',match_type:'fuzzy_product',match_label:'Fuzzy Product Match',supplier_product:'Cable Trays',evidence_source:'supplier price list',category:'Trays',location:'covered',brand:'not_requested',availability_confirmed:true}],
  invitation_status:'accepted',quotation_status:'submitted',profile_url:'/suppliers/s1',saved_price_available:true,email_status:'delivered',sms_status:'accepted'},
 {id:'m2',supplier_org_id:'s2',supplier_name:'Category Supplier',status:'partial',verification_status:'verified',service_coverage_status:'covered',reasons:['Approved main category capability in Electrical'],matched_categories:['Electrical'],covered_items:['Not an exact product'],invitation_status:'invited',
  item_matches:[{item_id:'it3',line_number:3,rfq_description:'Junction box',match_type:'fuzzy_product',match_label:'Fuzzy Product Match',supplier_product:'Junction Boxes',evidence_source:'supplier company profile',category:'Electrical',location:'unknown',brand:'not_requested',availability_confirmed:true}]},
 ],invitations:[{id:'i1',supplier_org_id:'s1',supplier_name:'Acme Materials',status:'accepted',quotation_status:'submitted',invited_at:'2026-11-01T10:00:00Z',created_at:'2026-11-01T10:00:00Z',email_status:'delivered',sms_status:'not_queued'},
 {id:'i2',supplier_org_id:'s2',supplier_name:'Category Supplier',status:'invited',reminder_eligible:true,invited_at:'2026-11-01T10:00:00Z',created_at:'2026-11-01T10:00:00Z',email_status:'accepted',sms_status:'failed'}],
 progress:'invitations_available',matching_status:'completed',matched_suppliers:94,total_candidates:130,product_matches:94,potential_suppliers:36,total_results:130,view:'product',
 item_summaries:[{item_id:'it1',line_number:1,description:'Copper cable 4mm',stage:'product',exact_product_matches:60,fuzzy_product_matches:34,fallback_suppliers:0,explanation:'94 supplier(s) list this product (60 exact, 34 fuzzy). Category fallback not used.'}],invited_suppliers:2,invitation_total:2,quotations_received:1,suppliers_evaluated:600,pending_suppliers:1,page_total:94,
 filter_options:{disciplines:['Electrical'],main_categories:[{id:'c1',name:'Electrical'}],subcategories:[{id:'c2',name:'Cables',parent_id:'c1'}]}};
const quotations={rfq_id:'r1',automatic_quotations:[{id:'q-auto-1',reference:'QT-AUTO01',supplier_org_id:'s1',supplier_name:'Acme Materials',status:'submitted',submission_source:'automatic',submitted_at:'2026-11-02T08:00:00Z',currency:'SAR',price_basis:'supply',covered_items:2,total_items:3,totals:{subtotal:'1000.00',vat:'150.00',total:'1150.00',currency:'SAR'}}],
 manual_quotations:[],preparing_automatic_count:0,preparing_manual_count:2,manual_pricing_required_count:1,total_submitted:1};
const notifications={rfq_id:'r1',total:2,limit:10,offset:0,counts:{queued:0,accepted:1,delivered:0,failed:1,bounced:0,skipped:0},records:[
 {id:'n1',supplier_org_id:'s1',supplier_name:'Acme Materials',contact_name:'Sara',destination:'s***@acme.test',channel:'email',template:'rfq_invitation',status:'accepted',status_group:'accepted',failure_reason:null,created_at:'2026-11-01T10:00:00Z',sent_at:'2026-11-01T10:01:00Z',invitation_id:'i1',retryable:false},
 {id:'n2',supplier_org_id:'s2',supplier_name:'Category Supplier',contact_name:null,destination:'+966•••123',channel:'sms',template:'rfq_invitation',status:'failed',status_group:'failed',failure_reason:'provider_error',created_at:'2026-11-01T10:00:00Z',sent_at:null,invitation_id:'i2',retryable:true}]};

function view({data=fixture,arabic=false,cooldown=false,embedded=false,id,admin=false,confirm=true}={}){
 let cursor=0;const state=[],requests=[],writes=[],messages=[],confirms=[];
 const store={favorites:[{supplier_org_id:'s1',name:'Acme Materials'}],data:structuredClone(data)};
 if(cooldown)store.data.invitations[1].next_reminder_at=new Date(Date.now()+86400000).toISOString();
 const rfqs=[{id:'r1',reference:'RFQ-001',title:'First RFQ',project_name:'Project Alpha',city:'Riyadh',status:'published'}, {id:'r2',reference:'RFQ-002',title:'Second RFQ',project_name:'Project Beta',city:'Jeddah',status:'published'}];
 const hooks={...React,useState(initial){const index=cursor++;if(!(index in state))state[index]=typeof initial==='function'?initial():initial;return[state[index],value=>state[index]=typeof value==='function'?value(state[index]):value];},useEffect(){},useRef(initial){const index=cursor++;if(!(index in state))state[index]={current:initial};return state[index];},useMemo:fn=>fn()};
 const button=({children,...props})=>React.createElement('button',props,children);
 const shared={
 'react':hooks,'next/link':{__esModule:true,default:({children,...props})=>React.createElement('a',props,children)},
 '@/lib/locale':{useLocale:()=>({arabic,t:value=>value})},
 '@/features/auth/session':{useSession:()=>({org:{id:'buyer'},user:{id:'user',is_admin:admin}})},
 '@/features/shared/toast':{useToast:()=>({success:message=>messages.push(message),error:message=>messages.push(message)})},
 '@/components/ui/button':{Button:button},
 '@/features/shared/ui':{State:({error,loading})=>error?React.createElement('div',{role:'alert'},error.message):loading?React.createElement('div',{role:'status'},'Loading'):null},
 '@/features/shared/server-list':{useServerList:base=>({rows:base?rfqs:[],controls:React.createElement('div',null,'Server RFQ search and paging'),reload(){},fetching:false})},
 '@/features/shared/admin-confirm':{adminConfirm:async message=>{confirms.push(message);return confirm;}},
 '@/lib/api/client':{json:JSON.stringify,assetUrl:route=>route?`https://api.test${route}`:'',apiUrl:route=>`https://api.test/${route}`,api:async(route,init)=>{writes.push({route,...init});if(route.endsWith('/reminders'))return{queued:1,message:'Queued'};const supplier=route.split('/').at(-1);if(init.method==='PUT')store.favorites.push({supplier_org_id:supplier,name:'Saved'});if(init.method==='DELETE')store.favorites=store.favorites.filter(row=>row.supplier_org_id!==supplier);return{};}},
 '@/lib/api/use-api':{useApi:route=>{requests.push(route);let value;
  if(route?.startsWith('rfqs/'))value={rfq:rfqs.find(row=>row.id===route.split('/')[1])||rfqs[0],items:[{main_category_id:'c1',quantity:'12',unit:'M'},{main_category_id:'c1',quantity:'3',unit:'M'}]};
  else if(route?.includes('/quotations-summary'))value=quotations;
  else if(route?.includes('/notifications?'))value=notifications;
  else if(route?.startsWith('matching/'))value=store.data;
  if(route?.startsWith('taxonomy/'))value=[{id:'c1',name_en:'Electrical',name_ar:'Electrical Arabic'}];
  if(route?.includes('/favorites?'))value=store.favorites;
  return{data:value,loading:false,fetching:false,reload(){}};}},
 './matching-model':model,'./matching-copy':copy,'./admin-matching-diagnostics':{AdminMatchingDiagnostics:()=>null},'./matched-suppliers.module.css':{__esModule:true,default:new Proxy({},{get:(_,name)=>name})},
 };
 const panels=compile(path.join(rfqsDir,'matching-panels.tsx'),shared);
 const ui=compile(path.join(rfqsDir,'matching-ui.tsx'),{...shared,'./matching-panels':panels});
 const local={...shared,'./matching-panels':panels,'./matching-ui':ui};
 const table=compile(path.join(rfqsDir,'matching-supplier-table.tsx'),local);
 const drawer=compile(path.join(rfqsDir,'matching-supplier-drawer.tsx'),local);
 const component=compile(path.join(rfqsDir,'matched-suppliers.tsx'),{...local,'./matching-supplier-table':table,'./matching-supplier-drawer':drawer,'./matching-export-modal':{MatchingExportModal:()=>null}});
 function expand(node){if(Array.isArray(node))return node.map(expand);if(!React.isValidElement(node))return node;if(typeof node.type==='function')return expand(node.type(node.props));return React.cloneElement(node,{},...React.Children.toArray(expand(node.props.children)));}
 const render=()=>{cursor=0;return expand(component.Matching({id:id||undefined,embedded}));};
 return{render,state,requests,writes,messages,store,confirms};
}
function nodes(node,out=[]){if(Array.isArray(node)){node.forEach(child=>nodes(child,out));return out;}if(!React.isValidElement(node))return out;out.push(node);nodes(node.props.children,out);return out;}
const text=node=>React.isValidElement(node)?text(node.props.children):Array.isArray(node)?node.map(text).join(''):String(node??'');
const find=(tree,type,label)=>nodes(tree).find(node=>node.type===type&&(text(node)===label||node.props['aria-label']===label));
const tabLabel=node=>text(React.Children.toArray(node.props.children)[0]);
const tab=(tree,label)=>nodes(tree).find(node=>node.props.role==='tab'&&tabLabel(node)===label);
const flush=async()=>{for(let i=0;i<5;i++)await new Promise(resolve=>setImmediate(resolve));};
const statValues=tree=>nodes(tree).filter(node=>node.props.className==='statValue').map(text);
/** Opens a supplier row's action menu and runs one of its items. */
async function menuAction(v,supplier,item){
 let tree=v.render();const trigger=find(tree,'button',`Actions: ${supplier}`);assert.ok(trigger,`actions menu for ${supplier}`);
 trigger.props.onClick();tree=v.render();
 const entries=nodes(tree).filter(node=>node.props.role==='menuitem');
 const entry=entries.find(node=>text(node)===item);assert.ok(entry,`${item} in ${entries.map(text).join(', ')}`);
 if(entry.props.onClick)entry.props.onClick();await flush();return v.render();
}
const menuItems=(v,supplier)=>{let tree=v.render();find(tree,'button',`Actions: ${supplier}`).props.onClick();tree=v.render();
 const items=nodes(tree).filter(node=>node.props.role==='menuitem').map(text);find(tree,'button',`Actions: ${supplier}`).props.onClick();v.render();return items;};
const markup=tree=>renderToStaticMarkup(tree);
const results=(requests,fragment)=>requests.filter(route=>route?.startsWith('matching/')&&route.includes(fragment));

test('default view: product matches first, six tabs, database counts, 10 per page with accurate range',()=>{
 const v=view({id:'r1'}),tree=v.render(),html=markup(tree);
 assert.equal(nodes(tree).filter(node=>node.type==='h1').length,1);assert.match(html,/Matched suppliers/);
 assert.deepEqual(nodes(tree).filter(node=>node.props.role==='tab').map(tabLabel),['Product Matches','Potential Suppliers','Total Results','Invitations','Quotations','Notifications']);
 assert.equal(text(tab(tree,'Product Matches')),'Product Matches94','tabs show their database counts');
 assert.equal(tab(tree,'Product Matches').props['aria-selected'],true);
 // Summary statistics use backend database counts.
 assert.deepEqual(statValues(tree),['94','36','130','2','1']);
 assert.match(html,/Buyer workspace/);assert.match(html,/aria-current="page"/);assert.match(html,/Compare quotations/);
 // Only the active tab is fetched and rendered.
 assert.ok(v.requests.includes('matching/rfqs/r1/results?limit=10&offset=0'));
 assert.equal(v.requests.filter(route=>route&&/quotations-summary|notifications|view=total|view=potential|invitation_limit/.test(route)).length,0);
 assert.equal(nodes(tree).filter(node=>node.type==='table').length,1);
 assert.match(html,/Showing 1–10 of 94 suppliers/);
 assert.doesNotMatch(html,/Not an exact product|item:private-uuid|Automatic quotations|Notification records/);
 assert.equal(nodes(tree).filter(node=>node.type==='article').length,0,'oversized cards are gone');
});

test('server-side pagination, page size, search, filters and sort; matching engine is not limited',()=>{
 const v=view({id:'r1'});let tree=v.render();
 find(tree,'button','Next page').props.onClick();tree=v.render();
 assert.ok(v.requests.includes('matching/rfqs/r1/results?limit=10&offset=10'));
 const size=nodes(find(tree,'nav','Product Matches pages')).find(node=>node.type==='select');
 assert.deepEqual(nodes(size).filter(node=>node.type==='option').map(node=>node.props.value),[10,20,50]);
 size.props.onChange({target:{value:'20'}});tree=v.render();
 assert.ok(v.requests.includes('matching/rfqs/r1/results?limit=20&offset=0'));
 find(tree,'button','Next page').props.onClick();tree=v.render();
 const search=nodes(tree).find(node=>node.type==='input'&&node.props.type==='search');
 search.props.onChange({target:{value:'Acme'}});tree=v.render();
 nodes(tree).find(node=>node.type==='input'&&node.props.type==='search').props.onKeyDown({key:'Enter'});tree=v.render();
 assert.ok(v.requests.includes('matching/rfqs/r1/results?limit=20&offset=0&q=Acme'),'search resets to page one');
 const matchType=nodes(tree).find(node=>node.type==='select'&&nodes(node).some(option=>option.props.value==='exact'));
 matchType.props.onChange({target:{value:'exact'}});tree=v.render();
 nodes(tree).find(node=>node.type==='button'&&text(node).startsWith('Filters')).props.onClick();tree=v.render();
 assert.ok(nodes(tree).some(node=>node.type==='dialog'&&markup(node).includes('Advanced filters')),'advanced filters drawer');
 const discipline=nodes(tree).find(node=>node.type==='select'&&nodes(node).some(option=>text(option)==='All disciplines'));
 discipline.props.onChange({target:{value:'Electrical'}});tree=v.render();
 const sort=nodes(tree).find(node=>node.type==='select'&&nodes(node).some(option=>option.props.value==='name_desc'));
 sort.props.onChange({target:{value:'name'}});tree=v.render();
 assert.ok(v.requests.includes('matching/rfqs/r1/results?limit=20&offset=0&q=Acme&discipline=Electrical&match_type=exact&sort=name'));
 assert.match(markup(tree),/Clear filters/);
 const chips=nodes(tree).filter(node=>node.type==='button'&&/^Remove filter: /.test(node.props['aria-label']||'')).map(node=>node.props['aria-label']);
 assert.deepEqual(chips,['Remove filter: Search','Remove filter: Discipline','Remove filter: Match type'],'active filter chips');
 nodes(tree).find(node=>node.props['aria-label']==='Remove filter: Match type').props.onClick();tree=v.render();
 assert.ok(v.requests.includes('matching/rfqs/r1/results?limit=20&offset=0&q=Acme&discipline=Electrical&sort=name'),'removing a chip refetches page one');
 const invitation=nodes(tree).find(node=>node.type==='select'&&nodes(node).some(option=>option.props.value==='not_invited'));
 invitation.props.onChange({target:{value:'pending'}});tree=v.render();
 assert.ok(v.requests.includes('matching/rfqs/r1/results?limit=20&offset=0&q=Acme&discipline=Electrical&invitation=pending&sort=name'),'invitation filter is server-side');
 for(const route of results(v.requests,'results?'))assert.match(route,/limit=(10|20|50)&/);
});

test('tabs fetch lazily and preserve each tab state when switching',()=>{
 const v=view({id:'r1'});let tree=v.render();
 find(tree,'button','Next page').props.onClick();tree=v.render();
 tab(tree,'Potential Suppliers').props.onClick();tree=v.render();
 assert.ok(v.requests.includes('matching/rfqs/r1/results?limit=10&offset=0&view=potential'));
 tab(tree,'Total Results').props.onClick();tree=v.render();
 assert.ok(v.requests.includes('matching/rfqs/r1/results?limit=10&offset=0&view=total'));
 tab(tree,'Invitations').props.onClick();tree=v.render();
 assert.ok(v.requests.includes('matching/rfqs/r1/results?limit=1&offset=0&invitation_limit=10&invitation_offset=0'));
 assert.equal(nodes(tree).filter(node=>node.props.role==='tabpanel').length,1);
 tab(tree,'Product Matches').props.onClick();tree=v.render();
 const before=v.requests.length;tree=v.render();
 assert.equal(v.requests.slice(before).filter(route=>route?.includes('/results?')).at(0),'matching/rfqs/r1/results?limit=10&offset=10','product page preserved');
 assert.ok(!v.requests.slice(before).some(route=>route&&/view=total|view=potential|invitation_limit/.test(route)),'inactive tabs are not fetched');
});

test('potential suppliers: fallback notice and buyer-approved invitation only',async()=>{
 const potential={...fixture,matches:[{id:'m9',supplier_org_id:'s9',supplier_name:'Category Holder',status:'potential',match_group:'potential',verification_status:'verified',
  availability_note:'Relevant supplier category found. Requested product availability is not confirmed.',
  item_matches:[{item_id:'it1',line_number:1,rfq_description:'Copper cable 4mm',match_type:'subcategory',match_label:'Subcategory Match',supplier_product:'',evidence_source:'approved category capability',category:'Cables',location:'unknown',brand:'not_requested',availability_confirmed:false}]}],page_total:1};
 const v=view({id:'r1',data:potential});let tree=v.render();tab(tree,'Potential Suppliers').props.onClick();tree=v.render();let html=markup(tree);
 assert.match(html,/Subcategory Match/);assert.match(html,/Relevant supplier category found. Requested product availability is not confirmed./);
 assert.doesNotMatch(html,/data-type="(exact_product|fuzzy_product)"/,'fallback rows are never labelled as product matches');
 assert.match(html,/Product availability not confirmed/);assert.match(html,/Not invited/);
 await menuAction(v,'Category Holder','Send invitation');
 assert.equal(v.confirms.length,1,'invitation is confirmed first');assert.match(v.confirms[0],/potential supplier/);
 assert.equal(v.writes[0].route,'matching/rfqs/r1/potential-invitations');assert.deepEqual(JSON.parse(v.writes[0].body),{supplier_org_ids:['s9']});
});

test('supplier row is compact with expandable details, details drawer, profile link and shortlist',async()=>{
 const v=view({id:'r1'});let tree=v.render();
 const rows=nodes(tree).filter(node=>node.type==='tr'&&node.props['data-recommended']!==undefined);
 assert.equal(rows.length,2);
 const headers=nodes(nodes(tree).find(node=>node.type==='thead')).filter(node=>node.type==='th').map(text).filter(Boolean);
 assert.deepEqual(headers,['Details','Supplier','Matched product','Match type','Location coverage','Invitation status','Actions']);
 let html=markup(tree);assert.match(html,/Exact Product Match/);assert.match(html,/Copper Cable 4 mm/);assert.match(html,/For: Copper cable 4mm/);
 assert.match(html,/Riyadh/);assert.match(html,/Quotation received/);assert.match(html,/Shortlisted/);
 assert.doesNotMatch(html,/Why this supplier matched|Brand not stated|Requested brand listed/,'category and brand stay in details');
 find(tree,'button','Matching details: Acme Materials').props.onClick();tree=v.render();html=markup(tree);
 assert.match(html,/Why this supplier matched/);assert.match(html,/Cable tray/);assert.match(html,/Fuzzy Product Match/);assert.match(html,/Saved price available/);assert.match(html,/Cables/);
 // The supplier name (or a row click) opens the details drawer.
 nodes(tree).find(node=>node.type==='button'&&text(node)==='Acme Materials').props.onClick();tree=v.render();
 const dialog=nodes(tree).find(node=>node.type==='dialog'&&node.props.id==='matching-supplier-details');html=markup(dialog);
 for(const section of ['Company information','Matching reason','Matched RFQ items','Category and subcategory','Location coverage','Brand compatibility','Invitation history','Quotation status','Business contact'])assert.match(html,new RegExp(section),section);
 assert.match(html,/href="\/suppliers\/s1"/);assert.match(html,/View supplier profile/);
 assert.doesNotMatch(html,/1,150|unit price/i,'no internal pricing');
 // Shortlist through the row actions menu.
 await menuAction(v,'Acme Materials','Remove from shortlist');
 assert.equal(v.writes[0].method,'DELETE');assert.equal(v.writes[0].route,'organizations/buyer/favorites/s1');
 await menuAction(v,'Acme Materials','Shortlist supplier');assert.equal(v.writes[1].method,'PUT');
});

test('invitations tab: honest copy, paginated table, individual and selected bulk reminders, cooldown',async()=>{
 const v=view({id:'r1'});let tree=v.render();tab(tree,'Invitations').props.onClick();tree=v.render();const html=markup(tree);
 assert.match(html,/recorded invitation does not confirm email or SMS delivery/);
 assert.match(html,/app\/buyer\/compare\?rfq=r1/);assert.match(html,/Showing 1–2 of 2 invitations/);
 assert.match(html,/SMS: Failed/);assert.match(html,/Email: Accepted by provider/);
 const checkbox=nodes(tree).find(node=>node.type==='input'&&node.props.type==='checkbox'&&!node.props.disabled&&node.props['aria-label']==='Select Category Supplier');
 checkbox.props.onChange({target:{checked:true}});tree=v.render();
 const remind=find(tree,'button','Remind selected (1)');await remind.props.onClick();await new Promise(resolve=>setImmediate(resolve));
 assert.deepEqual(JSON.parse(v.writes[0].body),{invitation_ids:['i2']});assert.equal(v.writes[0].route,'rfqs/r1/reminders');
 tree=v.render();await find(tree,'button','Send reminder').props.onClick();
 assert.deepEqual(JSON.parse(v.writes[1].body),{invitation_ids:['i2']});
 assert.equal(v.confirms.length,0,'a single reminder needs no confirmation');await flush();
 tree=v.render();await find(tree,'button','Remind all pending (1)').props.onClick();await flush();
 assert.equal(v.confirms.length,1,'bulk reminders are confirmed');assert.equal(v.writes.length,3);
 const declined=view({id:'r1',confirm:false});let dtree=declined.render();tab(dtree,'Invitations').props.onClick();dtree=declined.render();
 await find(dtree,'button','Remind all pending (1)').props.onClick();await flush();assert.equal(declined.writes.length,0,'cancelled confirmation sends nothing');
 const cooled=view({id:'r1',cooldown:true});let ctree=cooled.render();tab(ctree,'Invitations').props.onClick();ctree=cooled.render();
 assert.ok(nodes(ctree).filter(node=>node.type==='input'&&node.props.type==='checkbox').every(node=>node.props.disabled));
 assert.equal(find(ctree,'button','Remind selected').props.disabled,true);
});

test('quotations tab: automatic and manual sub-tabs with reference, totals, view, PDF and compare',()=>{
 const v=view({id:'r1'});let tree=v.render();tab(tree,'Quotations').props.onClick();tree=v.render();let html=markup(tree);
 assert.ok(v.requests.includes('matching/rfqs/r1/quotations-summary'));
 assert.match(html,/QT-AUTO01/);assert.match(html,/1,150.00 SAR/);assert.match(html,/2\/3 items/);
 assert.match(html,/href="\/app\/buyer\/quote\/q-auto-1"/);assert.match(html,/https:\/\/api.test\/quotations\/q-auto-1\/export.pdf\?lang=en/);
 assert.match(html,/href="\/app\/buyer\/compare\?rfq=r1"/);
 tab(tree,'Manual quotations').props.onClick();tree=v.render();html=markup(tree);
 assert.match(html,/No manual quotations submitted yet/);assert.match(html,/Invited suppliers are preparing quotations/);
});

test('notifications tab separates delivery groups and never treats invitations as delivered',async()=>{
 const v=view({id:'r1'});let tree=v.render();tab(tree,'Notifications').props.onClick();tree=v.render();const html=markup(tree);
 assert.ok(v.requests.includes('matching/rfqs/r1/notifications?limit=10&offset=0'));
 for(const label of ['Queued','Provider accepted','Delivered','Failed','Bounced','Skipped'])assert.ok(find(tree,'button',`${label}${label==='Provider accepted'||label==='Failed'?1:0}`),label);
 assert.match(html,/Provider accepted is not the same as delivered/);assert.match(html,/Provider error/);assert.match(html,/s\*\*\*@acme.test/);
 find(tree,'button','Failed1').props.onClick();tree=v.render();
 assert.ok(v.requests.includes('matching/rfqs/r1/notifications?limit=10&offset=0&group=failed'));
 const resend=find(tree,'button','Resend');assert.ok(resend,'buyers resend through the reminder endpoint');
 await resend.props.onClick();assert.equal(v.writes[0].route,'rfqs/r1/reminders');assert.deepEqual(JSON.parse(v.writes[0].body),{invitation_ids:['i2']});
 const admin=view({id:'r1',admin:true});let atree=admin.render();tab(atree,'Notifications').props.onClick();atree=admin.render();
 await find(atree,'button','Retry').props.onClick();
 assert.equal(admin.writes[0].route,'notifications/admin/outbox/n2/retry');
 assert.deepEqual(JSON.parse(admin.writes[0].body),{confirmed_not_accepted:false});
 await find(atree,'button','Retry all failed').props.onClick();
 assert.equal(admin.writes[1].route,'notifications/admin/outbox/retry-failed');
 assert.deepEqual(JSON.parse(admin.writes[1].body),{rfq_id:'r1',channel:null});
});

test('searchable RFQ selector: server search, selection resets every tab to its first page',()=>{
 const v=view();let tree=v.render();
 const open=()=>{nodes(tree).find(node=>node.type==='button'&&node.props.id==='matching-rfq').props.onClick();tree=v.render();};
 const pick=reference=>{nodes(tree).find(node=>node.props.role==='option'&&text(node).startsWith(reference)).props.onClick();tree=v.render();};
 open();assert.match(markup(tree),/Server RFQ search and paging/);pick('RFQ-001');
 assert.doesNotMatch(markup(tree),/Server RFQ search and paging/,'picker closes after selection');
 find(tree,'button','Next page').props.onClick();tree=v.render();
 open();pick('RFQ-002');
 assert.ok(v.requests.includes('rfqs/r2'));assert.ok(v.requests.includes('matching/rfqs/r2/results?limit=10&offset=0'));
 const html=markup(tree);assert.match(html,/Project Beta/);assert.match(html,/Jeddah/);assert.match(html,/15 M/);assert.match(html,/RFQ-002/);
 for(const label of ['Delivery location','Discipline','Category','Total requested quantity'])assert.match(html,new RegExp(label));
 assert.match(html,/href="\/app\/buyer\/rfqs\/r2"/);assert.match(html,/href="\/app\/buyer\/rfqs\/r2\?edit=1"/);
});

test('statuses follow evidence; inconsistent results are flagged',()=>{
 assert.equal(model.matchingState(fixture).label,'completed');
 assert.equal(model.matchingState({...fixture,progress:'matching_failed'}).label,'failed');
 assert.equal(model.matchingState({...fixture,progress:'draft'}).label,'draft');
 assert.equal(model.matchingState({...fixture,progress:'matching_queued'}).label,'queued');
 assert.equal(model.matchingState({...fixture,progress:'matching_in_progress'},true).label,'review');
 assert.equal(model.matchingState({...fixture,progress:'no_eligible_suppliers'}).inconsistent,true);
 assert.equal(model.matchingState({...fixture,progress:'matching_in_progress'}).inconsistent,false,'Old results can legitimately coexist with a queued rerun');
 const html=markup(view({id:'r1',data:{...fixture,progress:'no_eligible_suppliers'}}).render());assert.match(html,/recorded results disagree/);
});

test('Arabic uses translated labels, original supplier names and RTL; embedded view omits the selector',()=>{
 const html=markup(view({id:'r1',arabic:true}).render());
 assert.match(html,/dir="rtl"/);assert.ok(html.includes(copy.matchingArabic['Matched suppliers']));assert.ok(html.includes(copy.matchingArabic['Product Matches']));
 assert.match(html,/Acme Materials/);assert.doesNotMatch(html,/\?{3}/);
 const embedded=view({id:'r1',embedded:true}).render();const markupEmbedded=markup(embedded);
 assert.doesNotMatch(markupEmbedded,/id="matching-rfq"|Find another RFQ|Breadcrumb/);
 for(const label of ['Product Matches','Potential Suppliers','Invitation status','Location coverage','Exact delivery location match','Send invitation','Advanced filters'])assert.ok(copy.matchingArabic[label],`Arabic for ${label}`);assert.equal(nodes(embedded).filter(node=>node.type==='h1').length,0);
});

test('model: query paths send only active filters and page ranges are exact',()=>{
 const query={...model.emptySupplierQuery(),q:' steel ',brand:'Hilti',offset:20,limit:10};
 assert.equal(model.supplierResultsPath('r1','product',query),'matching/rfqs/r1/results?limit=10&offset=20&q=steel&brand=Hilti');
 assert.equal(model.supplierResultsPath('r1','potential',query),'matching/rfqs/r1/results?limit=10&offset=20&view=potential&q=steel&brand=Hilti');
 assert.equal(model.supplierResultsPath('r1','total',query),'matching/rfqs/r1/results?limit=10&offset=20&view=total&q=steel&brand=Hilti');
 assert.equal(model.activeFilterCount(query),1);
 assert.deepEqual({...model.pageRange(0,10,94)},{from:1,to:10,total:94,page:1,pages:10});
 assert.deepEqual({...model.pageRange(90,10,94)},{from:91,to:94,total:94,page:10,pages:10});
 assert.equal(model.pageRange(0,10,0).total,0);
 assert.equal(model.notificationsPath('r1',{limit:10,offset:0,channel:'sms',group:''}),'matching/rfqs/r1/notifications?limit=10&offset=0&channel=sms');
});

test('broad categories never become exact material evidence, and unsupported reason data stays hidden',()=>{
 assert.equal(model.matchEvidence(fixture.matches[1]),'category');
 assert.equal(model.matchEvidence({...fixture.matches[1],reasons:['item:uuid','coverage:100%'],match_levels:[]}),null);
 // Location is a supporting signal: a product match outside the stated service cities stays a product match.
 assert.equal(model.isRecommended({...fixture.matches[0],service_coverage_status:'not covered'}),true);
 assert.equal(model.isProductMatch({status:'potential'}),false);assert.equal(model.isPotential({status:'potential'}),true);
 assert.equal(model.bestMatchType({item_matches:[{match_type:'subcategory'},{match_type:'fuzzy_product'}]}),'fuzzy_product');
 assert.equal(model.toTab('filtered'),'product');
 assert.equal(model.eligibilityReason({status:'no_capability'}),'capability');
 assert.equal(model.eligibilityReason({status:'ineligible',reasons:['Missing required project qualifications.']}),'qualifications');
 assert.equal(model.eligibilityReason({status:'coverage_unknown'}),'coverage');
 assert.ok(model.isSubmitted('awarded'));assert.equal(model.isSubmitted('draft'),false);
});

test('invalid delivery city is flagged for correction and unconfirmed request words are shown',()=>{
 const data=structuredClone(fixture);
 data.delivery_city_issue='The delivery city repeats the RFQ title or a material description.';
 data.matches[0].item_matches[0].unconfirmed_terms='anc';
 const v=view({id:'r1',data});let tree=v.render();
 let html=markup(tree);
 assert.match(html,/Delivery city needs correction/);assert.match(html,/no supplier was rejected because of it/);
 assert.match(html,/href="\/app\/buyer\/rfqs\/r1\?edit=1"/);
 find(tree,'button','Matching details: Acme Materials').props.onClick();tree=v.render();html=markup(tree);
 assert.match(html,/Not found in any supplier product data; confirm in the quotation: anc/);
 assert.doesNotMatch(markup(view({id:'r1'}).render()),/Delivery city needs correction/);
});

test('statistic cards are clickable, use API values and open their tab lazily',()=>{
 const v=view({id:'r1'});let tree=v.render();
 const cards=nodes(tree).filter(node=>node.props.className==='statCard');
 assert.equal(cards.length,5);
 assert.deepEqual(cards.map(node=>text(nodes(node).find(child=>child.props.className==='statLabel'))),['Product Matches','Potential Suppliers','Total Results','Invitations','Quotations Received']);
 cards[3].props.onClick();tree=v.render();
 assert.equal(tab(tree,'Invitations').props['aria-selected'],true);
 assert.ok(v.requests.includes('matching/rfqs/r1/results?limit=1&offset=0&invitation_limit=10&invitation_offset=0'));
 const other=view({id:'r1',data:{...fixture,product_matches:7,potential_suppliers:0,total_results:7,invited_suppliers:0,quotations_received:0}});
 const otree=other.render();assert.deepEqual(statValues(otree),['7','0','7','0','0'],'never hardcoded');
 assert.match(markup(otree),/aria-disabled="true"[^>]*>Compare quotations/,'compare is disabled without quotations');
});

test('row actions follow supplier status and viewer permissions',()=>{
 const base={id:'x',supplier_org_id:'sx',supplier_name:'X',status:'eligible',item_matches:[]};
 const all={shortlist:true,invite:true,remind:true};
 assert.deepEqual([...model.allowedActions(base,all)],['details','shortlist']);
 assert.deepEqual([...model.allowedActions({...base,profile_url:'/suppliers/sx'},all)],['details','profile','shortlist']);
 assert.ok(!model.allowedActions(base,all).includes('invite'),'product matches are not manually invited here');
 assert.ok(model.allowedActions({...base,status:'potential'},all).includes('invite'));
 assert.ok(!model.allowedActions({...base,status:'potential'},{...all,invite:false}).includes('invite'),'admins and closed RFQs cannot invite');
 assert.ok(!model.allowedActions({...base,status:'potential',invitation_status:'invited',invitation_id:'i'},all).includes('invite'),'no duplicate invitation');
 assert.ok(model.allowedActions({...base,invitation_status:'invited',invitation_id:'i'},all).includes('remind'));
 assert.ok(!model.allowedActions({...base,invitation_status:'invited',invitation_id:'i'},{...all,remind:false}).includes('remind'));
 assert.ok(!model.allowedActions({...base,invitation_status:'declined',invitation_id:'i'},all).includes('remind'));
 assert.ok(!model.allowedActions({...base,invitation_status:'accepted',invitation_id:'i',quotation_status:'submitted',quotation_id:'q'},all).includes('remind'),'no reminder after a quotation');
 assert.ok(model.allowedActions({...base,quotation_id:'q',quotation_status:'submitted'},all).includes('quotation'));
 const v=view({id:'r1'});
 assert.deepEqual(menuItems(v,'Acme Materials'),['View details','View supplier profile','Remove from shortlist']);
 const admin=view({id:'r1',admin:true,data:{...fixture,matches:[{...fixture.matches[0],status:'potential',invitation_status:null,quotation_status:null}]}});
 assert.ok(!menuItems(admin,'Acme Materials').includes('Send invitation'),'administrators never invite potential suppliers');
});

test('row reminder and view quotation use the recorded invitation and submitted quotation',async()=>{
 const data=structuredClone(fixture);
 Object.assign(data.matches[1],{invitation_status:'invited',invitation_id:'i2',quotation_status:null});
 Object.assign(data.matches[0],{quotation_id:'q-auto-1'});
 const v=view({id:'r1',data});
 let tree=await menuAction(v,'Category Supplier','Send reminder');
 assert.equal(v.writes[0].route,'rfqs/r1/reminders');assert.deepEqual(JSON.parse(v.writes[0].body),{invitation_ids:['i2']});
 find(tree,'button','Actions: Acme Materials').props.onClick();tree=v.render();
 const link=nodes(tree).find(node=>node.props.role==='menuitem'&&text(node)==='View quotation');
 assert.equal(link.props.href,'/app/buyer/quote/q-auto-1');
});

test('bulk invitation of potential suppliers is confirmed and limited to uninvited rows',async()=>{
 const rows=[{id:'p1',supplier_org_id:'sp1',supplier_name:'Potential One',status:'potential',item_matches:[]},
  {id:'p2',supplier_org_id:'sp2',supplier_name:'Potential Two',status:'potential',item_matches:[]},
  {id:'p3',supplier_org_id:'sp3',supplier_name:'Already Invited',status:'potential',invitation_status:'invited',invitation_id:'i3',item_matches:[]}];
 for(const confirm of [false,true]){
  const v=view({id:'r1',confirm,data:{...fixture,matches:rows}});let tree=v.render();tab(tree,'Potential Suppliers').props.onClick();tree=v.render();
  const boxes=nodes(tree).filter(node=>node.type==='input'&&node.props.type==='checkbox'&&/^Select (Potential|Already)/.test(node.props['aria-label']||''));
  assert.deepEqual(boxes.map(node=>node.props['aria-label']),['Select Potential One','Select Potential Two','Select Already Invited'],'all rows selectable for export');
  nodes(tree).find(node=>node.props['aria-label']==='Select all suppliers on this page').props.onChange({target:{checked:true}});tree=v.render();
  assert.ok(find(tree,'button','Export Selected to Excel'));
  await find(tree,'button','Invite selected (2)').props.onClick();await flush();
  assert.equal(v.confirms.length,1);assert.match(v.confirms[0],/2 potential suppliers/);
  if(confirm)assert.deepEqual(JSON.parse(v.writes[0].body),{supplier_org_ids:['sp1','sp2']});
  else assert.equal(v.writes.length,0,'nothing is sent when the buyer cancels');
 }
});

test('location coverage distinguishes exact city, other cities and unspecified coverage',()=>{
 const row=(lines,extra={})=>({status:'eligible',item_matches:lines.map(location=>({location})),...extra});
 assert.equal(model.locationCoverage(row(['covered']),'Riyadh'),'exact');
 assert.equal(model.locationCoverage(row([],{service_locations:['riyadh ']}),'Riyadh'),'exact');
 assert.equal(model.locationCoverage(row(['not_covered']),'Riyadh'),'other_cities');
 assert.equal(model.locationCoverage(row([],{service_locations:['Jeddah']}),'Riyadh'),'other_cities');
 assert.equal(model.locationCoverage(row(['unknown']),'Riyadh'),'unspecified');
 assert.equal(model.locationCoverage(row([]),''),'no_city');
 assert.equal(model.locationCoverage(row(['invalid_city']),'Steel pipe'),'city_issue');
 assert.equal(model.locationCoverage(row(['country_conflict']),'Riyadh'),'country');
 assert.equal(model.invitationKey({invitation_status:'invited'}),'pending');
 assert.equal(model.invitationKey({invitation_status:'accepted',quotation_status:'submitted'}),'quoted');
 assert.equal(model.invitationKey({}),'not_invited');
 assert.equal(model.companyInitials('Acme Materials Trading'),'AM');assert.equal(model.companyInitials(''),'—');
});

test('details drawer shows only published contact details and honest invitation history',()=>{
 const data=structuredClone(fixture);
 Object.assign(data.matches[0],{business_email:'sales@acme.test',business_phone:'+966500000000',website:'acme.test',description:'Cables and trays',invited_at:'2026-11-01T10:00:00Z',reminder_count:2});
 const v=view({id:'r1',data});let tree=v.render();
 nodes(tree).find(node=>node.type==='button'&&text(node)==='Acme Materials').props.onClick();tree=v.render();
 const html=markup(nodes(tree).find(node=>node.type==='dialog'&&node.props.id==='matching-supplier-details'));
 assert.match(html,/mailto:sales@acme.test/);assert.match(html,/https:\/\/acme.test/);assert.match(html,/Cables and trays/);
 assert.match(html,/Reminders sent/);assert.match(html,/Email<\/dt><dd>Delivered/);assert.match(html,/SMS<\/dt><dd>Accepted by provider/);
 assert.match(html,/A recorded invitation does not confirm email or SMS delivery/);
 const quiet=view({id:'r1'});let qtree=quiet.render();
 nodes(qtree).find(node=>node.type==='button'&&text(node)==='Category Supplier').props.onClick();qtree=quiet.render();
 assert.match(markup(qtree),/No public business contact published/);
});
