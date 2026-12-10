"""Local synthetic QA only. No external navigation or submission."""
from urllib.parse import quote
HTML = """<form id="f"><label>Name <input id="name" required></label>
<label>Category <select id="category" required><option value="">Choose</option><option value="test">Test</option></select></label>
<button type="submit">Submit test</button></form><p id="receipt"></p>
<script>document.querySelector('#f').onsubmit=e=>{e.preventDefault();document.querySelector('#receipt').textContent='LOCAL-QA-RECEIVED';document.querySelector('#f').hidden=true;};</script>"""
URL='data:text/html;charset=utf-8,'+quote(HTML)

def playwright_qa():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser=p.chromium.launch()
        try:
            page=browser.new_context(offline=True).new_page()
            page.goto(URL)
            page.locator('#name').fill('Local QA')
            page.locator('#category').select_option('test')
            if not page.locator('#f').evaluate('(f)=>f.checkValidity()'):
                raise RuntimeError('Invalid test fields')
            page.get_by_role('button',name='Submit test').click()
            page.locator('#receipt').wait_for(state='visible')
            if page.locator('#receipt').inner_text()!='LOCAL-QA-RECEIVED' or page.locator('#f').is_visible():
                raise RuntimeError('Receipt not verified')
            return {'engine':'playwright','verified':True,'scope':'local_fixture'}
        finally:
            browser.close()

def selenium_qa():
    from selenium import webdriver
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import Select, WebDriverWait
    options=webdriver.ChromeOptions()
    options.add_argument('--headless=new')
    driver=webdriver.Chrome(options=options)
    try:
        driver.get(URL)
        driver.find_element(By.ID,'name').send_keys('Local QA')
        Select(driver.find_element(By.ID,'category')).select_by_value('test')
        if not driver.execute_script("return document.querySelector('#f').checkValidity()"):
            raise RuntimeError('Invalid test fields')
        driver.find_element(By.CSS_SELECTOR,'button').click()
        WebDriverWait(driver,10).until(lambda d:d.find_element(By.ID,'receipt').text=='LOCAL-QA-RECEIVED' and not d.find_element(By.ID,'f').is_displayed())
        return {'engine':'selenium','verified':True,'scope':'local_fixture'}
    finally:
        driver.quit()

def run_form_qa(engine='auto'):
    if engine=='selenium':
        return selenium_qa()
    if engine=='playwright':
        return playwright_qa()
    try:
        return playwright_qa()
    except Exception:
        return selenium_qa()
