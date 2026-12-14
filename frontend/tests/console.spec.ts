import {test,expect} from '@playwright/test';
test('Mock diagnosis, report, trace and history reload',async({page})=>{
 const errors:string[]=[];page.on('pageerror',error=>errors.push(error.message));
 await page.goto('/');
 await expect(page.getByRole('heading',{name:'从故障现象，到证据与根因'})).toBeVisible();
 await page.getByRole('button',{name:'开始诊断'}).click();
 await expect(page.getByRole('heading',{name:'checkout',exact:true})).toBeVisible();
 await expect(page.getByText('connection_pool_exhaustion',{exact:true})).toBeVisible();
 await page.getByRole('button',{name:'自反馈',exact:true}).click();
 await expect(page.getByText('SUPPORTED',{exact:true}).first()).toBeVisible();
 await page.getByRole('button',{name:/执行轨迹/}).click();
 await expect(page.getByText('委派子任务',{exact:true}).first()).toBeVisible();
 await page.screenshot({path:'results/console-desktop.png',fullPage:true});
 await page.reload();
 await page.locator('.history-item').first().click();
 await page.getByRole('button',{name:'诊断报告',exact:true}).click();
 await expect(page.getByRole('heading',{name:'checkout',exact:true})).toBeVisible();
 await page.setViewportSize({width:390,height:844});
 await page.screenshot({path:'results/console-mobile.png',fullPage:true});
 expect(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth)).toBeTruthy();
 expect(errors).toEqual([]);
});

test('failed historical diagnosis explains budgets and hides raw events by default',async({page})=>{
 const response=await page.request.get('/api/sessions');
 const rows=await response.json();
 const failed=rows.find((r:any)=>r.error==='model_budget_exhausted');
 test.skip(!failed,'No saved failed real session; do not create API charges for a UI test');
 await page.goto('/');
 await expect(page.getByLabel('总 Token 预算')).toHaveValue('100000');
 await page.getByTestId('session-'+failed.id).click();
 await expect(page.locator('.failure-explanation')).toContainText('预算已耗尽');
 await page.getByRole('button',{name:/执行轨迹/}).click();
 await expect(page.getByText('一条操作合并工具请求与返回。模型通信和完整事件保留在开发日志中。')).toBeVisible();
 await expect(page.getByText('llm_requested',{exact:true})).toHaveCount(0);
 await page.getByRole('checkbox',{name:/显示原始开发事件/}).check();
 await expect(page.getByText('llm_requested',{exact:true}).first()).toBeVisible();
 await page.screenshot({path:'results/failure-explanation.png',fullPage:true});
});

test('successful real-case history shows per-case evaluation without calling model',async({page})=>{
 const sid='6efe38dd70b04a778599170a0113f8e6';
 const response=await page.request.get('/api/sessions/'+sid);
 test.skip(response.status()!==200,'Saved real validation session absent');
 await page.goto('/');
 await page.getByTestId('session-'+sid).click();
 await expect(page.locator('.evaluation-result')).toContainText('联合匹配：正确');
 await expect(page.locator('.evaluation-result')).toContainText('过程里程碑：3/3');
 await page.screenshot({path:'results/cloudops-success.png',fullPage:true});
});
