/** Non-scan UX and account regression checks. Requires a disposable API that
 * identifies itself at /sidecar/__qa__. Refuses to run on an ordinary live site.
 * Credentials are read only from the environment. No provider/scan calls. */
import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { chromium } from 'playwright';
import AxeBuilder from '@axe-core/playwright';

const base = process.env.E2E_BASE;
const dir = process.env.E2E_REPORT_DIR;
assert(base && dir, 'Set E2E_BASE and E2E_REPORT_DIR for the disposable environment');
const browser = await chromium.launch({executablePath:process.env.E2E_BROWSER_PATH, args:['--no-sandbox','--use-angle=swiftshader','--enable-unsafe-swiftshader']});
const results = [], errors = [], forbidden = [];
const suffix = Date.now().toString(36), username = `qa_ux_${suffix}`, password = 'Qa7!Temporary-Only';
let userId, csrf, ctx, page;
const record = async (name, fn) => {
 const start = Date.now();
 try { await fn(); results.push({name,status:'passed',ms:Date.now()-start}); console.log('PASS',name); }
 catch(e) { results.push({name,status:'failed',error:e.message.slice(0,1200),ms:Date.now()-start}); console.log('FAIL',name,e.message.slice(0,180)); }
};
const assertNoOverflow = async () => assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true,'Page overflows horizontally');
const goto = async id => { await page.goto(`${base}${id==='account'?'/account':`/admin/${id}`}`); await page.locator('main h1').first().waitFor(); await page.waitForTimeout(300); };
const api = async (method, path, data, expected=[200]) => {
 const r=await ctx.request.fetch(base+'/fortress/access'+path,{method,data,headers:{'X-GeoInt-CSRF':csrf??'',Origin:base}});
 assert(expected.includes(r.status()),`${method} ${path}: expected ${expected}, got ${r.status()}`);
 return r.headers()['content-type']?.includes('json') ? r.json() : r.body();
};
try {
 await mkdir(dir,{recursive:true});
 ctx=await browser.newContext({storageState:process.env.E2E_STORAGE_STATE,viewport:{width:1440,height:900}});
 const marker=await ctx.request.get(base+'/sidecar/__qa__');
 assert.equal(marker.status(),200,'Disposable-environment marker missing; refusing account writes');
 assert.equal((await marker.json()).qa_sandbox,true,'This is not the disposable QA server');
 await ctx.addInitScript(()=>sessionStorage.setItem('geoint.tab-session','1'));
 await ctx.route('**/*', route=>{
  const r=route.request(), u=new URL(r.url());
  if(!['127.0.0.1','localhost'].includes(u.hostname)&&/^https?:$/.test(u.protocol)) return route.abort();
  if(!['GET','HEAD','OPTIONS'].includes(r.method())&&!u.pathname.startsWith('/fortress/access/')) {forbidden.push({method:r.method(),path:u.pathname});return route.abort();}
  return route.continue();
 });
 page=await ctx.newPage(); page.on('pageerror',e=>errors.push(e.message));
 if(!process.env.E2E_STORAGE_STATE) {
  await page.goto(base+'/admin/users?local=1');
  await page.getByLabel('Username',{exact:true}).fill(process.env.E2E_ADMIN_USER);
  await page.getByLabel('Password',{exact:true}).fill(process.env.E2E_ADMIN_PASSWORD);
  await page.getByRole('button',{name:'Sign in',exact:true}).click();
  const currentPassword=page.getByLabel('Current password',{exact:true});
  await currentPassword.waitFor({timeout:4000}).catch(()=>{});
  if(await currentPassword.count()) {
   const next=process.env.E2E_ADMIN_NEW_PASSWORD;
   assert(next,'Set E2E_ADMIN_NEW_PASSWORD for the disposable admin first-login password change');
   await currentPassword.fill(process.env.E2E_ADMIN_PASSWORD);
   await page.getByLabel('New password',{exact:true}).fill(next);
   await page.getByLabel('Confirm new password',{exact:true}).fill(next);
   await page.getByRole('button',{name:'Save',exact:true}).click();
  }
  await page.locator('main h1').first().waitFor();
 }
 const session=await api('GET','/session'); assert.equal(session.authenticated,true);csrf=session.csrf;
 const roles=(await api('GET','/admin/roles')).items;
 await record('All configured roles are discoverable',async()=>{assert(roles.length>=3);assert(roles.some(r=>r.role_id==='platform_admin'));});
 await record('Create-user validation, single role and UI creation',async()=>{
  await goto('users');await page.getByRole('button',{name:'Add user',exact:true}).click();
  const d=page.getByRole('dialog');
  assert.equal(await d.locator('[role=radiogroup][aria-label=Role] input:checked').count(),1);
  await d.getByLabel('Username',{exact:true}).fill('ab');
  await d.getByLabel('Temporary password',{exact:true}).fill('weak');
  assert.equal(await d.getByRole('button',{name:'Create user',exact:true}).isDisabled(),true);
  await d.getByLabel('Username',{exact:true}).fill(username);
  await d.getByLabel('Full name (optional)',{exact:true}).fill('QA disposable user');
  await d.getByLabel('Temporary password',{exact:true}).fill(password);
  await d.getByRole('button',{name:'Create user',exact:true}).click();
  await page.getByRole('heading',{name:'User created',exact:true}).waitFor();
  await page.getByRole('dialog').getByRole('button',{name:'Close',exact:true}).last().click();
  const found=await api('GET',`/admin/users?q=${username}`);assert.equal(found.total,1);userId=found.items[0].user_id;
 });
 if(!userId) {
  const made=await api('POST','/admin/users',{email:username,full_name:'QA disposable user',roles:['watchstander'],password,send_invite:false},[200,201]);userId=made.user.user_id;
 }
 await record('Duplicate username is rejected',()=>api('POST','/admin/users',{email:username,full_name:'Duplicate',roles:['watchstander'],send_invite:false},[409]));
 await record('Edit user details through the UI',async()=>{
  await goto('users');await page.getByLabel('Search users').fill(username);
  const row=page.getByRole('row').filter({hasText:username});await row.getByRole('button',{name:/Actions for/}).click();
  await page.getByRole('menuitem',{name:/edit details/i}).click();
  const d=page.getByRole('dialog');await d.getByLabel('Full name (optional)').fill('QA renamed user');await d.getByRole('button',{name:'Save changes',exact:true}).click();
  assert.equal((await api('GET',`/admin/users/${userId}`)).full_name,'QA renamed user');await d.getByRole('button',{name:'Close',exact:true}).last().click();
 });
 for(const role of roles.filter(r=>r.assignable!==false)) await record(`Assign and persist role: ${role.role_id}`,async()=>{
  const out=await api('PUT',`/admin/users/${userId}/roles`,{roles:[{role_id:role.role_id}]});assert.equal(out.pending_role_requests.length,0);
  assert.deepEqual((await api('GET',`/admin/users/${userId}`)).roles.map(r=>r.role_id),[role.role_id]);
 });
 await api('PUT',`/admin/users/${userId}/roles`,{roles:[{role_id:'watchstander'}]});
 await record('Role expiry and unknown roles are rejected',async()=>{
  await api('PUT',`/admin/users/${userId}/roles`,{roles:[{role_id:'watchstander',expires_at:'2020-01-01T00:00:00Z'}]},[400,422]);
  await api('PUT',`/admin/users/${userId}/roles`,{roles:[{role_id:'qa_missing_role'}]},[400,404,422]);
 });
 await record('Disable, reject sign-in, and re-enable a user',async()=>{
  await api('POST',`/admin/users/${userId}/status`,{status:'disabled'});
  const other=await browser.newContext();try{const r=await other.request.post(base+'/fortress/access/login',{data:{email:username,password},headers:{Origin:base}});assert.equal(r.status(),401);}finally{await other.close();}
  await api('POST',`/admin/users/${userId}/status`,{status:'active'});
 });
 await record('Temporary password, change password, user permission limits and CSRF',async()=>{
  const other=await browser.newContext();try {
   let r=await other.request.post(base+'/fortress/access/login',{data:{email:username,password},headers:{Origin:base}});assert.equal(r.status(),200);let s=await r.json();assert.equal(s.status,'password_change_required');
   r=await other.request.post(base+'/fortress/access/change-password',{data:{current_password:password,new_password:password+'-New7!'},headers:{Origin:base,'X-GeoInt-CSRF':s.csrf}});assert.equal(r.status(),200);
   r=await other.request.get(base+'/fortress/access/admin/users');assert.equal(r.status(),403);
   r=await other.request.post(base+'/fortress/access/change-password',{data:{current_password:password+'-New7!',new_password:password+'-Again8!'},headers:{Origin:base}});assert.equal(r.status(),403);
  }finally{await other.close();}
 });
 await record('User browser view loads while admin and scan controls stay denied',async()=>{
  const other=await browser.newContext();try{
   const login=await other.request.post(base+'/fortress/access/login',{data:{email:username,password:password+'-New7!'},headers:{Origin:base}});assert.equal(login.status(),200);
   const session=await login.json();assert.equal(session.status,'ok');
   assert.equal((await other.request.get(base+'/fortress/access/admin/users')).status(),403);
   assert.equal((await other.request.get(base+'/fortress/scan/status')).status(),403);
   const userPage=await other.newPage();
   await userPage.route('**/*',route=>{const u=new URL(route.request().url());if(['127.0.0.1','localhost'].includes(u.hostname)||!/^https?:$/.test(u.protocol))return route.continue();return route.abort();});
   await userPage.goto(base+'/?local=1');await userPage.locator('body').waitFor();
   const text=await userPage.locator('body').innerText();
   assert(!/User Management|Border & region scans|Service accounts/.test(text),'User was shown an administrator-only area');
   assert(!/No access policy|Internal Server Error|Something went wrong on the server/.test(text),'User workspace showed an access or server error');
   await userPage.close();
  }finally{await other.close();}
 });
 await record('Self-deletion and self-disable are refused',async()=>{
  await api('DELETE',`/admin/users/${session.user.id}`,undefined,[400,403,409,422]);
  await api('POST',`/admin/users/${session.user.id}/status`,{status:'disabled'},[400,403,409,422]);
 });
 await record('Custom role lifecycle and permissions',async()=>{
  const id=`qa_role_${suffix}`;
  await api('POST','/admin/roles',{role_id:id,name:'QA temporary role',permissions:['geoint.alerts.view'],region_scope:'granted'},[200,201]);
  try {await api('PUT',`/admin/roles/${id}`,{name:'QA updated role',permissions:['geoint.imagery.view'],region_scope:'granted'});assert((await api('GET','/admin/roles')).items.some(r=>r.role_id===id&&r.name==='QA updated role'));}
  finally{await api('DELETE',`/admin/roles/${id}`);}
 });
 await record('Region group lifecycle and membership assignment',async()=>{
  const g=await api('POST','/admin/region-groups',{name:`QA group ${suffix}`,location_ids:[]},[200,201]);
  const id=g.group_id;assert(id);try{
   await api('PATCH',`/admin/region-groups/${id}`,{name:`QA group updated ${suffix}`,location_ids:[]});
   const grants=await api('PUT',`/admin/users/${userId}/regions`,{direct:[],groups:[{group_id:id}]});assert(grants.groups.some(x=>x.group_id===id));
   await api('PUT',`/admin/users/${userId}/regions`,{direct:[],groups:[]});
  }finally{await api('DELETE',`/admin/region-groups/${id}`);}
 });
 await record('Service account create, list and revoke',async()=>{
  const made=await api('POST','/admin/service-accounts',{name:`QA bot ${suffix}`,permissions:['geoint.alerts.view'],region_scope:'granted',location_ids:[]},[200,201]);
  assert(made.token?.startsWith('gs_'));assert(made.sa_id);assert((await api('GET','/admin/service-accounts')).items.some(x=>x.sa_id===made.sa_id));
  await api('DELETE',`/admin/service-accounts/${made.sa_id}`);
 });
 await record('Audit chain verifies after account and role mutations',async()=>assert.equal((await api('GET','/admin/audit/verify')).ok,true));
 await record('Password reset and session revocation',async()=>{
  const reset=await api('POST',`/admin/users/${userId}/reset`,{send_email:false});assert(reset.token);
  await api('DELETE',`/admin/users/${userId}/sessions`);
 });
 for(const id of ['overview','users','roles','sessions','service-accounts','regions','locations','manual-scan','operations','data','alerts','corrections','audit','account']) await record(`Page loads: ${id}`,async()=>{
  await goto(id);const text=await page.locator('main').innerText();assert(!/Something went wrong on the server|No access policy|Internal Server Error|This page is not available/.test(text));await assertNoOverflow();
 });
 for(const width of [320,375,768,1024,1440,1920]) await record(`Responsive schedule and monthly choices: ${width}px`,async()=>{
  await page.setViewportSize({width,height:900});await goto('manual-scan');
  const picker=page.getByTestId('schedule-picker');await picker.getByRole('radio',{name:'Monthly',exact:true}).check();
  const select=picker.getByLabel('Day of the month');assert.equal(await select.locator('option').count(),32);
  for(const value of ['29','30','31','-1']) await select.selectOption(value);
  assert.match(await picker.getByRole('status').innerText(),/last day of every month/);
  await assertNoOverflow();
  await page.screenshot({path:`${dir}/schedule-${width}.png`});
 });
 await record('Weekly selection, keyboard use and validation hint',async()=>{
  const picker=page.getByTestId('schedule-picker');await picker.getByRole('radio',{name:'Weekly',exact:true}).check();
  await picker.getByRole('checkbox',{name:'Wednesday',exact:true}).check();assert.match(await picker.getByRole('status').innerText(),/Monday, Wednesday/);
  await picker.getByRole('checkbox',{name:'Monday',exact:true}).uncheck();await picker.getByRole('checkbox',{name:'Wednesday',exact:true}).uncheck();assert.match(await picker.getByRole('status').innerText(),/Choose at least one weekday/);
  await picker.getByRole('radio',{name:'Daily',exact:true}).focus();await page.keyboard.press('Space');assert.equal(await picker.getByRole('radio',{name:'Daily',exact:true}).isChecked(),true);
 });
 for(const width of [320,768,1440]) await record(`Create-user dialog fits viewport and retains focus: ${width}px`,async()=>{
  await page.setViewportSize({width,height:650});await goto('users');await page.getByRole('button',{name:'Add user',exact:true}).click();
  const d=page.getByRole('dialog');const box=await d.boundingBox();assert(box.x>=0&&box.y>=0&&box.x+box.width<=width+1&&box.y+box.height<=651);
  assert.equal(await d.evaluate(el=>el.scrollWidth<=el.clientWidth+1),true,'Dialog horizontal overflow');
  await page.keyboard.press('Escape');await d.waitFor({state:'hidden'});await page.waitForTimeout(100);assert.equal(await page.getByRole('button',{name:'Add user',exact:true}).evaluate(e=>e===document.activeElement),true,'Focus did not return to the opener');
 });
 for(const id of ['users','roles','manual-scan','account']) await record(`Accessibility audit: ${id}`,async()=>{
  await page.setViewportSize({width:1280,height:900});await goto(id);
  const audit=await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21aa']).analyze();
  assert.deepEqual(audit.violations.map(v=>({id:v.id,impact:v.impact,nodes:v.nodes.length,target:v.nodes[0]?.target,summary:v.nodes[0]?.failureSummary})),[]);
 });
 await record('Delete temporary user through typed-confirmation UI',async()=>{
  await goto('users');await page.getByLabel('Search users').fill(username);const row=page.getByRole('row').filter({hasText:username});await row.getByRole('button',{name:/Actions for/}).click();await page.getByRole('menuitem',{name:'Delete user',exact:true}).click();
  const d=page.getByRole('dialog');assert.equal(await d.getByRole('button',{name:'Delete user',exact:true}).isDisabled(),true);await d.getByRole('textbox').fill(username);await d.getByRole('button',{name:'Delete user',exact:true}).click();await d.waitFor({state:'hidden'});
  assert.equal((await api('GET',`/admin/users?q=${username}`)).total,0);userId=null;
 });
 await record('No scan or provider operations were requested',async()=>assert.deepEqual(forbidden,[]));
 await record('No uncaught browser exceptions',async()=>assert.deepEqual(errors,[]));
} finally {
 if(userId&&ctx&&csrf) await api('DELETE',`/admin/users/${userId}`).catch(()=>{});
 await writeFile(dir+'/browser-results.json',JSON.stringify({results,errors,forbidden},null,2));
 await browser.close();
}
console.log(JSON.stringify({passed:results.filter(r=>r.status==='passed').length,failed:results.filter(r=>r.status==='failed').length}));
process.exitCode=results.some(r=>r.status==='failed')?1:0;
