import random
import time
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager

# ==========================================
# CONFIGURATION
# ==========================================
FORM_URL = "https://forms.gle/NuGWfMDpDSJ4Ztyd7"

MIN_SLEEP = 0.1
MAX_SLEEP = 0.3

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
"ganeshpawar620@gmail.com"
]

age_options = ["18","18","18","18", "21", "24","Above 26" ] 
gender_options = ["Male", "Male", "Male", "Male","Female", "Male", "Female"]
yes_no = ["Yes"]
spending_options = ["Below", "500", "1000", "Above"]
review_options = ["Always", "Sometimes", "Rarely", "Never"]
delivery_options = ["Cash on Delivery", "Online Payment"]
return_freq_options = ["Yes", "No", "Sometimes"]
preference_options = ["Yes", "No", "Depends on product"]
reason_options = ["Convenience", "Low price", "More variety", "Saves time", "Easy returns"]

frequency_options = ["Very frequently", "Frequently", "Occasionally", "Rarely"]
satisfaction_options = ["Very satisfied", "Satisfied", "Neutral"]

platform_options = ["Amazon India",  "Flipkart",  "Meesho",  "Myntra","Blinkit","Blinkit","Zepto"]
product_options = ["Clothes",  "Electronics", "Footwear", "Accessories", "Books", ]
influence_options = ["Price", "Discounts", "Reviews", "Brand", "Delivery time", "Return policy"] 
cancel_reasons = ["Wrong product", "Late delivery", "Changed my mind", "Address issue", "Quality issue", "Not applicable"]

# ==========================================
# SETUP DRIVER
# ==========================================
options = Options()
options.add_argument("--start-maximized")
driver = webdriver.Chrome(options=options)
wait = WebDriverWait(driver, 15)

# ==========================================
# ADVANCED SMART HELPER FUNCTIONS
# ==========================================
def fast_sleep():
    time.sleep(random.uniform(MIN_SLEEP, MAX_SLEEP))

def click_element(element, is_dropdown_option=False):
    """Smooth scroll for normal elements, instant click for sensitive dropdown options."""
    if not is_dropdown_option:
        driver.execute_script("arguments[0].scrollIntoView({behavior: 'smooth', block: 'center'});", element)
        time.sleep(0.15)
        
    try:
        element.click()
    except:
        driver.execute_script("arguments[0].click();", element)

def get_question_container(question_text):
    xpath = f'//div[@role="listitem"][contains(., "{question_text}")]'
    return wait.until(EC.presence_of_element_located((By.XPATH, xpath)))

def find_smart_option(container, role, choice_text):
    if choice_text == "Satisfied":
        xpath = f'.//*[@role="{role}" and contains(@data-value, "Satisfied") and not(contains(@data-value, "Very")) and not(contains(@data-value, "Not"))]'
    elif choice_text == "Frequently":
        xpath = f'.//*[@role="{role}" and contains(@data-value, "Frequently") and not(contains(@data-value, "Very"))]'
    elif choice_text == "500":
        xpath = f'.//*[@role="{role}" and contains(@data-value, "500") and not(contains(@data-value, "Below"))]'
    elif choice_text == "1000":
        xpath = f'.//*[@role="{role}" and contains(@data-value, "1000") and not(contains(@data-value, "500"))]'
    else:
        xpath = f'.//*[@role="{role}" and (contains(@data-value, "{choice_text}") or contains(@aria-label, "{choice_text}"))]'
        
    options = container.find_elements(By.XPATH, xpath)
    if options: return options[0]
    raise Exception(f"Option '{choice_text}' not found")

def answer_single_choice(question_text, choice_text):
    try:
        container = get_question_container(question_text)
        try:
            option = find_smart_option(container, "radio", choice_text)
        except:
            option = find_smart_option(container, "checkbox", choice_text)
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
            option = find_smart_option(container, "checkbox", item)
            click_element(option)
            time.sleep(0.05)
    except Exception as e:
        print(f"[ERROR] '{question_text}' -> {e}")

def answer_dropdown(question_text, choice_text):
    try:
        container = get_question_container(question_text)
        
        # 1. Click to open dropdown
        dropdown_box = container.find_element(By.XPATH, './/div[@role="listbox"]')
        click_element(dropdown_box)
        time.sleep(0.8) # Wait for fade-in animation
        
        # 2. Extract ALL options on the page
        all_options = driver.find_elements(By.XPATH, '//div[@role="option"]')
        
        # 3. Filter to ONLY currently visible ones (prevents clicking old detached menus)
        visible_options = [opt for opt in all_options if opt.is_displayed()]
        
        target_option = None
        for opt in visible_options:
            val = opt.get_attribute("data-value") or ""
            text = opt.text or ""
            
            if choice_text == "Satisfied":
                if "Satisfied" in val and "Very" not in val and "Not" not in val: target_option = opt; break
            elif choice_text == "Frequently":
                if "Frequently" in val and "Very" not in val: target_option = opt; break
            elif choice_text == "500":
                if "500" in val and "Below" not in val: target_option = opt; break
            elif choice_text == "1000":
                if "1000" in val and "500" not in val: target_option = opt; break
            else:
                if choice_text in val or choice_text in text: target_option = opt; break
                
        if target_option:
            # Pass True to prevent scroll-breaking the popup menu
            click_element(target_option, is_dropdown_option=True)
            time.sleep(0.2)
        else:
            raise Exception(f"Visible option '{choice_text}' not found")
            
    except Exception as e:
        print(f"[ERROR] '{question_text}' dropdown -> {e}")

def answer_text_input(question_text, text):
    try:
        container = get_question_container(question_text)
        input_box = container.find_element(By.XPATH, './/input[@type="text"] | .//textarea')
        driver.execute_script("arguments[0].scrollIntoView({behavior: 'smooth', block: 'center'});", input_box)
        time.sleep(0.1)
        input_box.send_keys(text)
        fast_sleep()
    except Exception as e:
        print(f"[ERROR] '{question_text}' -> Failed to input text")


# ==========================================
# MAIN EXECUTION
# ==========================================
def fill_form(current_email):
    # Ensure fresh state for every run
    driver.delete_all_cookies()
    driver.get(FORM_URL)
    
    email_box = wait.until(EC.presence_of_element_located((By.XPATH, '//input[@type="email"]')))
    email_box.send_keys(current_email)
    fast_sleep()

    answer_single_choice("Your Age Group", random.choice(age_options))
    answer_single_choice("Gender", random.choice(gender_options))
    answer_single_choice("Are you a student?", random.choice(yes_no))
    answer_single_choice("Do you use online shopping apps/websites?", random.choice(yes_no))
    
    answer_dropdown("How often do you shop online?", random.choice(frequency_options))
    
    answer_multiple_choice("Which platforms do you use?", platform_options, 2)
    answer_multiple_choice("What do you mostly buy online?", product_options, 2)
    
    answer_single_choice("What is your average spending per order?", random.choice(spending_options))
    
    answer_multiple_choice("What factors influence your purchase?", influence_options, 2)
    
    answer_single_choice("Do you check reviews before buying?", random.choice(review_options))
    
    cancel = random.choice(yes_no)
    answer_single_choice("Have you ever faced order cancellation", cancel)
    if cancel == "Yes":
        answer_multiple_choice("If yes, what was the reason", cancel_reasons, 1, 2)
        
    answer_single_choice("Which delivery option do you prefer?", random.choice(delivery_options))
    
    answer_dropdown("How satisfied are you with online shopping?", random.choice(satisfaction_options))
    
    answer_single_choice("Do you return products often?", random.choice(return_freq_options))
    answer_single_choice("Would you prefer online shopping over offline", random.choice(preference_options))
    answer_single_choice("What is the main reason you use online shopping?", random.choice(reason_options))
    
    suggestions = [
    "Excellent delivery service",    "Very fast checkout process",    "App interface is clean",
    "Loved the flower packaging",    "Please improve search feature",    "Add more bouquet combinations",
    "Very easy to place order",    "Delivery person was polite",    "App works smoothly",
    "Need more filter categories",    "Please reduce delivery charges",    "Great app experience overall",
    "Add wishlist feature",    "Please add reorder option",    "Very helpful support team",
    "Need more color options",    "App is very responsive",    "Flowers lasted long",
    "Nice product quality",    "Add delivery time selection",    "App performance is good",
    "Need express delivery option",    "Add special occasion reminders",    "Please add gift wrapping option",
    "Checkout is very fast",    "Need better product images",    "Add customer chat support",
    "Very satisfied with service",    "App design is modern",    "Need more discount offers",
    "Add recommended products section",    "Delivery tracking was accurate",    "Please add cancel order option",
    "Easy payment process",    "App loads quickly",    "Need order edit option",    "Add voice search feature",
    "Very good flower freshness",    "Please add favorite products",    "Simple and clean layout",
    "Need delivery notifications",    "Add loyalty rewards program",    "Checkout experience was smooth",
    "Please add product reviews section",    "Easy login process",    "App rarely crashes",
    "Add estimated delivery time",    "Need better navigation menu",    "App is very useful",
    "Add more premium flowers",    "Very affordable pricing",    "Need better coupon system",
    "Add more payment gateways",    "Very good customer experience",    "App animations look nice",
    "Please improve stability",    "Add seasonal flower collections",    "Need multi-language support",
    "Very easy registration process",    "Add gift message option",    "App works perfectly",
    "Please add profile editing option",    "Very smooth scrolling",    "Need more product details",
    "Add flower care instructions",    "Easy to track orders",    "App performance improved",
    "Add save for later option",    "Very secure payment system",    "Need push notifications",
    "Add quick buy option",    "App design is attractive",    "Very easy to browse products",
    "Please add return option",    "Add delivery scheduling",    "Very responsive interface",
    "Need better loading optimization",    "Add personalized recommendations",    "App is well designed",
    "Very professional packaging",    "Please add product comparison",    "Add stock availability indicator",
    "Easy account management",    "Very helpful notifications",    "Need faster app startup",    "Add more categories",
    "App is very reliable",    "Please add feedback option",    "Add order confirmation alerts",
    "Very convenient payment methods",    "Need better checkout UI",    "Add recent orders section",
    "App feels premium",    "Very nice overall experience",    "Add more customization options",
    "Please improve UI responsiveness",    "Add user tutorials",    "Very efficient ordering system",
    "Need better product sorting",    "Add automatic address detection","App is very intuitive"
    "Great variety of flowers available",
"Please add same-day delivery option",
"Checkout process is very simple",
"App navigation is very smooth",
"Add more seasonal flower offers",
"Need more bouquet size options",
"Delivery arrived earlier than expected",
"Packaging was neat and secure",
"App works fast on mobile",
"Please improve product search accuracy",
"Add flower subscription service",
"Need more festival themed bouquets",
"Delivery tracking worked perfectly",
"Add more budget friendly bouquets",
"Flower quality was excellent",
"App interface is very user friendly",
"Please add reminder for birthdays",
"Add quick reorder button",
"Need more customization for bouquets",
"App performance is stable",
"Delivery notifications are helpful",
"Checkout process is very clear",
"Add combo gift options",
"Flowers were very fresh",
"Please improve filter options",
"Add location based flower suggestions",
"Need more premium bouquet designs",
"App design looks professional",
"Add order history filters",
"Delivery timing was accurate",
"Add flower subscription reminders",
"Checkout is very convenient",
"Need more local flower options",
"App works smoothly on slow internet",
"Add gift card purchase option",
"Flowers were beautifully arranged",
"Need better category organization",
"Add option to schedule delivery time",
"App loads quickly every time",
"Add bouquet preview before checkout",
"Delivery staff was professional",
"Add more payment wallets",
"Need improved search suggestions","App animations are smooth","Add quick product comparison","Delivery updates were very accurate","Add order repeat button","App design is simple and clear","Please improve product descriptions","Add option for handwritten messages","Flowers smelled amazing","Need more romantic bouquet themes","App navigation is intuitive","Add instant order confirmation","Delivery arrived safely","Add product popularity indicators","Need better product sorting filters",
"App response time is quick","Add more floral color themes","Checkout page is clean","Add bouquet size comparison","Delivery person handled flowers carefully",
"Need improved coupon visibility","App feels lightweight and fast","Add delivery instructions option","Flowers were packed carefully","Add option to edit address easily",
"Need more wedding flower collections",
"App has good usability","Add live delivery tracking","Checkout works smoothly",
"Add quick category navigation","Delivery was very smooth",
"Add bouquet recommendation system","App UI is very attractive",
"Add option for bulk orders","Flowers arrived fresh and bright","Need better product tags",
"App works perfectly on my phone","Add reminder for anniversaries","Checkout is very fast",
"Add product popularity ranking","Delivery service was excellent","Add flower care guide section","Need better search filters","App performance is impressive","Add more flower color options","Checkout process feels premium","Add smart bouquet suggestions","Delivery notifications were helpful","Add easy refund request option","Flowers looked exactly like photos","Need more bouquet packaging styles","App is simple to understand","Add loyalty points system","Checkout was very secure","Add bouquet customization preview","Delivery arrived on time","Add more festive flower collections","App design feels modern","Need better product labeling","Add order status notifications","Flowers were vibrant and fresh",
"Checkout flow is smooth","Add option to favorite products",
"Delivery tracking is accurate","Need more affordable options","App interface feels professional",
"Add birthday flower reminders","Checkout page loads instantly","Add bouquet popularity indicators",
"Delivery service is reliable","Add personalized recommendations",
"Flowers were packaged safely","Need more bouquet variations","App navigation is very easy","Add order update notifications","Checkout design looks clean","Add fast reorder option","Delivery was quick and smooth","Add bouquet gift wrapping styles",
"App feels well optimized","Need better category icons","Add seasonal promotions","Flowers looked very fresh","Checkout system works great","Add smart product filters","Delivery tracking worked well",
"Add quick payment option","App feels very polished","Need more bouquet descriptions","Add flower care instructions section",
"Checkout is easy to understand","Add bouquet popularity filters","Delivery notifications were clear",
"Add bouquet suggestion engine","App interface is modern","Need better browsing experience","Add delivery ETA updates","Flowers were very beautiful",
"Checkout is very user friendly",
"Add product preview zoom","Delivery service was smooth",
"Add order confirmation messages",
"App works great overall","Need more flower bundle offers",
"Add bouquet comparison feature",
"Flowers stayed fresh longer","Checkout is quick and reliable",
"Add quick checkout button","Delivery was handled professionally",
"Add flower recommendation engine",
"App looks visually appealing","Need better order history view",
"Add instant order summary","Flowers quality exceeded expectations",
"Checkout interface is neat","Add personalized bouquet suggestions",
"Delivery system is efficient","Add bouquet popularity charts","App works without lag",
"Need improved search speed","Add bouquet color filter","Flowers were carefully packed","Checkout process feels smooth","Add delivery reminder notifications",
"Delivery experience was great","Add recommended bouquet section",
"App is very responsive","Need better product images","Add fast payment confirmation","Flowers were very vibrant","Checkout process is seamless","Add address auto fill feature","Delivery was punctual",
"Add trending bouquet section","App performance is reliable","Need improved product categories",
"Add bouquet suggestion based on events",
"Flowers were fresh and fragrant","Checkout system is intuitive","Add order progress updates","Delivery arrived safely","Add favorite flower collections","App navigation works perfectly",
"Need improved search results","Add bouquet recommendation AI","Flowers looked premium quality","Checkout is very smooth","Add notification for deals","Delivery updates were timely","Add bouquet packaging preview","App design is elegant",
"Need more bouquet shapes","Add festival bouquet suggestions",
"Flowers arrived in perfect condition",
"Checkout interface is clean","Add gift recommendation feature",
"Delivery staff was courteous","Add bouquet rating system","App user experience is excellent"
]
    answer_text_input("Any suggestion to improve", random.choice(suggestions))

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
