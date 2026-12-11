import random
import time
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

# ==========================================
# CONFIGURATION
# Questionnaire on Antecedents Influencing
# Investors' Behaviour in the Digital Age
# (Questions extracted from "Google form.pdf")
# ==========================================
FORM_URL = "https://forms.gle/6HKpirhJQQwC2HR56"

MIN_SLEEP = 0.0001
MAX_SLEEP = 0.0003

# 5-point Likert scale, left -> right as shown in the grids
LIKERT = ["Strongly Disagree", "Disagree", "Neither Agree nor Disagree", "Agree", "Strongly Agree"]
# Weights so answers spread out but lean slightly positive (like real respondents)
LIKERT_WEIGHTS = [1, 1, 2, 3, 3]

# ==========================================
# DATA LISTS
# ==========================================
email_list = [
"sandeepshavan901@gmail.com",
"nitinchavan269@gmail.com",
"vikaschavan653@gmail.com",
"sunilchavan820@gmail.com",
"maheshchavan517@gmail.com",
"ganeshchavan366@gmail.com",
"rahulgaikwad291@gmail.com",
"aniketgaikwad772@gmail.com",
"rohitgaikwad408@gmail.com",
"sachingaikwad615@gmail.com",
"sandeepsgaikwad901@gmail.com",
"nitingaikwad254@gmail.com",
"vikasgaikwad673@gmail.com",
"sunilgaikwad842@gmail.com",
"maheshgaikwad311@gmail.com",
"ganeshgaikwad508@gmail.com",
"rahulkadam293@gmail.com",
"aniketkadam641@gmail.com",
"rohitkadam814@gmail.com",
"sachinkadam525@gmail.com",
"sandeepskadam739@gmail.com",
"nitinkadam208@gmail.com",
"vikaskadam915@gmail.com",
"sunilkadam461@gmail.com",
"maheshkadam707@gmail.com",
"ganeshkadam384@gmail.com",
"rahulmore248@gmail.com",
"aniketmore518@gmail.com",
"rohitmore773@gmail.com",
"sachinmore692@gmail.com",
"sandeepsmore340@gmail.com",
"nitinmore884@gmail.com",
"vikasmore621@gmail.com",
"sunilmore555@gmail.com",
"maheshmore720@gmail.com",
"ganeshmore903@gmail.com",
"rahuljagtap301@gmail.com",
"aniketjagtap712@gmail.com",
"rohitjagtap609@gmail.com",
"sachinjagtap852@gmail.com",
"sandeepsjagtap447@gmail.com",
"nitinjagtap268@gmail.com",
"vikasjagtap930@gmail.com",
"suniljagtap564@gmail.com",
"maheshjagtap701@gmail.com",
"ganeshjagtap338@gmail.com",
"rahulpawar218@gmail.com",
"aniketpawar649@gmail.com",
"rohitpawar884@gmail.com",
"sachinpawar501@gmail.com",
"sandeepspawar712@gmail.com",
"nitinpawar309@gmail.com",
"vikaspawar667@gmail.com",
"sunilpawar948@gmail.com",
"maheshpawar435@gmail.com",
"ganeshpawar620@gmail.com",
]

# --- Single choice questions ---
age_options = ["18-25", "26-35", "36-45", "46-60"]
gender_options = ["Male", "Female"]
education_options = ["S.S.C", "H.S.S.C", "graduate", "Postgraduate", "Professional qualification"]
occupation_options = ["Student", "Salaried employee", "Self-employed", "Business owner", "Professional"]
income_options = ["Below ₹25,000", "₹25,001-₹50,000", "₹50,001-₹75,000", "₹75,001-₹1,00,000", "Above ₹1,00,000"]
duration_options = ["Less than 1 year", "1-3 years", "4-6 years", "7-10 years", "More than 10 years"]
platform_options = ["YouTube", "Instagram", "Facebook", "X (Twitter)", "LinkedIn", "Financial websites or apps"]
frequency_options = ["Weekly", "Monthly", "Quarterly", "Annually", "Occasionally"]
yes_no = ["Yes", "No"]

# --- Multiple choice (checkbox) question ---
instrument_options = ["Stocks", "Mutual funds", "ETFs", "Bonds", "Fixed deposits", "Cryptocurrency", "Gold"]

# --- Likert matrices: (title or None, first-row snippet, number of rows) ---
matrices = [
    {"title": "Finfluencer Credibility",
     "row": "possess adequate knowledge", "rows": 7},
    {"title": "Trust in AI-Driven Financial Advice",
     "row": "provides reliable investment recommendations", "rows": 6},
    {"title": "Financial Literacy",
     "row": "relationship between risk and return", "rows": 7},
    {"title": "Technology Readiness",
     "row": "comfortable using digital technologies", "rows": 6},
    {"title": "Fear of Missing Out",
     "row": "earning returns from investment", "rows": 5},
    {"title": "Cybersecurity Concerns",
     "row": "possibility of my personal financial information", "rows": 6},
    {"title": "Social Media and Online Financial Information",
     "row": "important source of investment", "rows": 6},
    {"title": "Trust in Digital Financial Platforms",
     "row": "dependable investment-related services", "rows": 6},
    # Title was cut off in the PDF - matched by its first row instead
    {"title": None,
     "row": "I carefully evaluate investment opportunities", "rows": 9},
]

# ==========================================
# SETUP DRIVER
# ==========================================
options = Options()
options.page_load_strategy = "eager"
options.add_argument("--headless=new")
options.add_argument("--window-size=1920,1080")

driver = webdriver.Chrome(options=options)
wait = WebDriverWait(driver, 15, poll_frequency=0.2)

# ==========================================
# ADVANCED SMART HELPER FUNCTIONS
# ==========================================
def fast_sleep():
    time.sleep(random.uniform(MIN_SLEEP, MAX_SLEEP))

def click_element(element, is_dropdown_option=False):
    """Smooth scroll for normal elements, instant click for sensitive popup options."""
    if not is_dropdown_option:
        driver.execute_script("arguments[0].scrollIntoView({behavior: 'smooth', block: 'center'});", element)
        time.sleep(0.15)

    try:
        element.click()
    except:
        driver.execute_script("arguments[0].click();", element)

def normalize(text):
    """Lowercase + unify dashes so '18-25' matches '18–25' etc."""
    return (text or "").strip().lower().replace("–", "-").replace("—", "-").replace("\u00a0", " ")

def get_question_container(question_text):
    """Find the question card quickly, then fall back to an explicit wait."""
    xpath = f'//div[@role="listitem"][contains(., "{question_text}")]'
    found = driver.find_elements(By.XPATH, xpath)
    if found:
        return found[0]
    return wait.until(EC.presence_of_element_located((By.XPATH, xpath)))

def find_option(container, role, choice_text):
    """Pick a radio/checkbox: exact label match first, substring match second."""
    candidates = container.find_elements(By.XPATH, f'.//*[@role="{role}"]')
    target = normalize(choice_text)

    for el in candidates:
        for attr in (el.get_attribute("data-value"), el.get_attribute("aria-label"), el.text):
            if attr and normalize(attr) == target:
                return el
    for el in candidates:
        for attr in (el.get_attribute("data-value"), el.get_attribute("aria-label"), el.text):
            if attr and target in normalize(attr):
                return el
    raise Exception(f"Option '{choice_text}' not found")

def answer_single_choice(question_text, choice_text):
    try:
        container = get_question_container(question_text)
        try:
            option = find_option(container, "radio", choice_text)
        except Exception:
            option = find_option(container, "checkbox", choice_text)
        click_element(option)
        fast_sleep()
    except Exception as e:
        print(f"[ERROR] '{question_text}' -> {e}")

def answer_multiple_choice(question_text, options_list, min_sel=2, max_sel=4):
    try:
        container = get_question_container(question_text)
        count = random.randint(min_sel, min(len(options_list), max_sel))
        selected_items = random.sample(options_list, count)
        for item in selected_items:
            option = find_option(container, "checkbox", item)
            click_element(option)
            time.sleep(0.05)
        fast_sleep()
    except Exception as e:
        print(f"[ERROR] '{question_text}' -> {e}")

def pick_column(row_radios, choice_text, col_index):
    """Pick the Likert column inside one grid row (exact match, else index)."""
    target = normalize(choice_text)
    for el in row_radios:
        for attr in (el.get_attribute("data-value"), el.get_attribute("aria-label"), el.text):
            if attr and normalize(attr) == target:
                return el
    return row_radios[col_index]  # columns are always in left-to-right order

def answer_matrix(title, row_snippet, expected_rows):
    """Fill one Likert grid: one random answer per row, row by row."""
    try:
        container = None
        if title:
            try:
                c = get_question_container(title)
                if c.find_elements(By.XPATH, './/*[@role="radio"]'):
                    container = c
            except Exception:
                container = None
        if container is None:
            container = get_question_container(row_snippet)

        answers = [random.choices(LIKERT, LIKERT_WEIGHTS, k=1)[0] for _ in range(expected_rows)]

        # Strategy 1: Google exposes each grid row as its own listitem
        rows = [el for el in container.find_elements(By.XPATH, './/div[@role="listitem"]')
                if el.find_elements(By.XPATH, './/*[@role="radio"]')]

        if len(rows) == expected_rows:
            for row_el, choice in zip(rows, answers):
                row_radios = row_el.find_elements(By.XPATH, './/*[@role="radio"]')
                click_element(pick_column(row_radios, choice, LIKERT.index(choice)))
                time.sleep(0.05)
        else:
            # Strategy 2: radios come back row-major (5 columns x N rows)
            radios = container.find_elements(By.XPATH, './/*[@role="radio"]')
            if len(radios) < expected_rows * 5:
                raise Exception(f"Found only {len(radios)} radios, expected {expected_rows * 5}")
            for i, choice in enumerate(answers):
                row_radios = radios[i * 5:(i + 1) * 5]
                click_element(pick_column(row_radios, choice, LIKERT.index(choice)))
                time.sleep(0.05)
        fast_sleep()
    except Exception as e:
        print(f"[ERROR] matrix '{title or row_snippet}' -> {e}")

# ==========================================
# MAIN EXECUTION
# ==========================================
def fill_form(current_email):
    # Ensure fresh state for every run
    driver.delete_all_cookies()
    driver.get(FORM_URL)

    # Optional: only present if the form collects email addresses
    email_boxes = driver.find_elements(By.XPATH, '//input[@type="email"]')
    if email_boxes:
        email_box = email_boxes[0]
        email_box.clear()
        email_box.send_keys(current_email)
        fast_sleep()

    # --- Profile questions ---
    answer_single_choice("Age", random.choice(age_options))
    answer_single_choice("Gender", random.choice(gender_options))
    answer_single_choice("Educational qualification", random.choice(education_options))
    answer_single_choice("Occupation", random.choice(occupation_options))
    answer_single_choice("Monthly income", random.choice(income_options))

    # --- Investment experience ---
    answer_single_choice("How long have you been investing", random.choice(duration_options))
    answer_multiple_choice("Which investment instruments", instrument_options, 2, 5)

    # --- Finfluencers & platforms ---
    answer_single_choice("Do you follow finfluencers", random.choice(yes_no))
    answer_single_choice("Which platform do you primarily use", random.choice(platform_options))
    answer_single_choice("How frequently do you make investment decisions", random.choice(frequency_options))
    answer_single_choice("Do you use digital applications", random.choice(yes_no))
    answer_single_choice("Have you ever used AI-based tools", random.choice(yes_no))

    # --- Likert matrices ---
    for m in matrices:
        answer_matrix(m["title"], m["row"], m["rows"])

    submit_btn = wait.until(EC.element_to_be_clickable((By.XPATH, '//span[text()="Submit"]')))
    click_element(submit_btn)

    try:
        wait.until(EC.presence_of_element_located((By.XPATH, '//a[contains(text(), "Submit another response")]')))
        print(f"[SUCCESS] Form submitted for: {current_email}")
    except:
        print(f"[ERROR] Confirmation failed for {current_email}.")

print(f"Starting automation for {len(email_list)} emails...")
for i, email in enumerate(email_list):
    print(f"\nProcessing {i+1}/{len(email_list)}: {email}")
    fill_form(email)
    time.sleep(random.uniform(1.0, 2.0))

driver.quit()
print("\nALL DONE!")
