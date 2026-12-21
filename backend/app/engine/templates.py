from __future__ import annotations

from string import Formatter
from typing import Any

SUPPORTED_LANGS = ("en", "hinglish", "hi", "ta")

TEMPLATES: dict[str, dict[str, str]] = {
    # ------------------------------------------------------------------
    # Opening messages per NDR reason_code
    # ------------------------------------------------------------------
    "open_CUSTOMER_NOT_REACHABLE": {
        "en": (
            "Hi {name}, we couldn't reach you for your {brand} order ({awb}). "
            "Would you like to reschedule delivery (today to +3 days, no Sundays), "
            "update your address, switch to prepaid, or cancel the order?"
        ),
        "hinglish": (
            "Namaste {name}, aapka {brand} order ({awb}) deliver karne ke liye aapse sampark nahi ho paya. "
            "Kya aap delivery reschedule karna chahenge (aaj se 3 din tak, Sunday nahi), "
            "address update karein, prepaid pay karein, ya order cancel karein?"
        ),
        "hi": (
            "नमस्ते {name}, आपके {brand} ऑर्डर ({awb}) की डिलीवरी के लिए आपसे संपर्क नहीं हो पाया। "
            "क्या आप डिलीवरी दोबारा शेड्यूल करना चाहते हैं (आज से 3 दिन तक, रविवार को छोड़कर), "
            "पता बदलना चाहते हैं, प्रीपेड भुगतान करना चाहते हैं, या ऑर्डर रद्द करना चाहते हैं?"
        ),
        "ta": (
            "வணக்கம் {name}, உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரிக்காக உங்களை தொடர்பு கொள்ள முடியவில்லை. "
            "டெலிவரியை மீண்டும் திட்டமிட விரும்புகிறீர்களா (இன்று முதல் 3 நாட்கள் வரை, ஞாயிறு தவிர), "
            "முகவரியை மாற்றவா, ஆன்லைன் கட்டணம் செலுத்தவா, அல்லது ஆர்டரை ரத்து செய்யவா?"
        ),
    },
    "open_ADDRESS_ISSUE": {
        "en": (
            "Hi {name}, our courier couldn't locate the address for your {brand} order ({awb}). "
            "Please share your complete address with a nearby landmark and 6-digit pincode, "
            "or let us know if you'd like to cancel."
        ),
        "hinglish": (
            "Namaste {name}, aapke {brand} order ({awb}) ka address mil nahi paya. "
            "Kripya apna poora address, paas ka landmark aur 6-digit pincode bhejein, "
            "ya batayein agar order cancel karna hai."
        ),
        "hi": (
            "नमस्ते {name}, हमारे कूरियर को आपके {brand} ऑर्डर ({awb}) का पता नहीं मिल पाया। "
            "कृपया अपना पूरा पता, नजदीकी लैंडमार्क और 6 अंकों का पिनकोड साझा करें, "
            "या बताएं कि क्या आप ऑर्डर रद्द करना चाहते हैं।"
        ),
        "ta": (
            "வணக்கம் {name}, உங்கள் {brand} ஆர்டர் ({awb}) முகவரியை எங்களால் கண்டறிய முடியவில்லை. "
            "தயவுசெய்து முழு முகவரி, அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடை பகிரவும், "
            "அல்லது ஆர்டரை ரத்து செய்ய வேண்டுமா எனத் தெரிவிக்கவும்."
        ),
    },
    "open_FUTURE_DELIVERY_REQUESTED": {
        "en": (
            "Hi {name}, you requested a later delivery for your {brand} order ({awb}). "
            "Which day (today to +3 days, no Sundays) and slot (morning, afternoon, or evening) works best for you?"
        ),
        "hinglish": (
            "Namaste {name}, aapne apne {brand} order ({awb}) ki delivery baad mein rakhne ko kaha tha. "
            "Kaun sa din (aaj se 3 din tak, Sunday nahi) aur slot (morning, afternoon, ya evening) aapko suit karega?"
        ),
        "hi": (
            "नमस्ते {name}, आपने अपने {brand} ऑर्डर ({awb}) की डिलीवरी बाद में कराने का अनुरोध किया था। "
            "कौन सा दिन (आज से 3 दिन तक, रविवार नहीं) और समय (सुबह, दोपहर या शाम) आपके लिए ठीक रहेगा?"
        ),
        "ta": (
            "வணக்கம் {name}, உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரியை பின்னர் செய்யக் கேட்டிருந்தீர்கள். "
            "எந்த நாள் (இன்று முதல் 3 நாட்கள் வரை, ஞாயிறு தவிர) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) உங்களுக்கு வசதியாக இருக்கும்?"
        ),
    },
    "open_CUSTOMER_REFUSED": {
        "en": (
            "Hi {name}, our delivery partner noted that your {brand} order ({awb}) was refused. "
            "If this was a mistake, we can reschedule delivery or update the address. "
            "Otherwise, please confirm if you want us to return the order."
        ),
        "hinglish": (
            "Namaste {name}, hamare delivery partner ne note kiya ki aapka {brand} order ({awb}) refuse kiya gaya tha. "
            "Agar galti se hua ho to hum delivery reschedule ya address update kar sakte hain. "
            "Nahi to confirm karein agar order return karna hai."
        ),
        "hi": (
            "नमस्ते {name}, हमारे डिलीवरी पार्टनर ने दर्ज किया है कि आपका {brand} ऑर्डर ({awb}) लेने से मना किया गया था। "
            "यदि यह गलती से हुआ हो तो हम डिलीवरी दोबारा शेड्यूल कर सकते हैं। "
            "अन्यथा कृपया पुष्टि करें कि क्या ऑर्डर वापस भेजना है।"
        ),
        "ta": (
            "வணக்கம் {name}, உங்கள் {brand} ஆர்டர் ({awb}) மறுக்கப்பட்டதாக எங்கள் டெலிவரி பார்ட்னர் குறித்துள்ளார். "
            "இது தவறுதலாக நடந்திருந்தால் மீண்டும் டெலிவரிக்கு ஏற்பாடு செய்யலாம். "
            "இல்லையெனில் ஆர்டரை திருப்பி அனுப்ப வேண்டுமா என உறுதிப்படுத்தவும்."
        ),
    },
    "open_COD_NOT_READY": {
        "en": (
            "Hi {name}, delivery for your {brand} COD order ({awb}, Rs. {cod_amount}) was missed as cash wasn't ready. "
            "Would you like to switch to prepaid online payment, reschedule delivery, or cancel the order?"
        ),
        "hinglish": (
            "Namaste {name}, aapka {brand} COD order ({awb}, Rs. {cod_amount}) cash ready na hone ki wajah se deliver nahi ho paya. "
            "Kya aap prepaid online payment mein switch karna chahenge, delivery reschedule karein, ya order cancel karein?"
        ),
        "hi": (
            "नमस्ते {name}, नकद तैयार न होने के कारण आपके {brand} COD ऑर्डर ({awb}, ₹{cod_amount}) की डिलीवरी नहीं हो पाई। "
            "क्या आप प्रीपेड ऑनलाइन भुगतान करना चाहते हैं, डिलीवरी दोबारा शेड्यूल करना चाहते हैं, या ऑर्डर रद्द करना चाहते हैं?"
        ),
        "ta": (
            "வணக்கம் {name}, ரொக்கம் தயாராக இல்லாததால் உங்கள் {brand} COD ஆர்டர் ({awb}, ₹{cod_amount}) டெலிவரி செய்யப்படவில்லை. "
            "ஆன்லைன் ப்ரீபெய்டு கட்டணத்திற்கு மாறவா, டெலிவரியை மீண்டும் திட்டமிடவா, அல்லது ஆர்டரை ரத்து செய்யவா?"
        ),
    },
    "open_default": {
        "en": (
            "Hi {name}, we couldn't complete delivery for your {brand} order ({awb}). "
            "Reply to reschedule (today to +3 days, no Sundays), update your address, switch to prepaid, or cancel."
        ),
        "hinglish": (
            "Namaste {name}, aapka {brand} order ({awb}) deliver nahi ho paya. "
            "Delivery reschedule (aaj se 3 din tak, Sunday nahi), address update, prepaid, ya cancel karne ke liye reply karein."
        ),
        "hi": (
            "नमस्ते {name}, आपका {brand} ऑर्डर ({awb}) डिलीवर नहीं हो पाया। "
            "डिलीवरी दोबारा शेड्यूल करने, पता बदलने, प्रीपेड भुगतान करने, या रद्द करने के लिए उत्तर दें।"
        ),
        "ta": (
            "வணக்கம் {name}, உங்கள் {brand} ஆர்டர் ({awb}) டெலிவரி செய்ய முடியவில்லை. "
            "மீண்டும் திட்டமிட, முகவரி மாற்ற, ப்ரீபெய்டு கட்டணத்திற்கு மாற அல்லது ரத்து செய்ய பதிலளிக்கவும்."
        ),
    },
    # ------------------------------------------------------------------
    # Slot / Date / Address collection
    # ------------------------------------------------------------------
    "ask_slot": {
        "en": (
            "Sure! Please share your preferred delivery date (today to +3 days, no Sundays) "
            "and time slot (morning, afternoon, or evening)."
        ),
        "hinglish": (
            "Bilkul! Kripya apni pasand ki delivery date (aaj se 3 din tak, Sunday nahi) "
            "aur time slot (morning, afternoon, ya evening) batayein."
        ),
        "hi": (
            "ज़रूर! कृपया अपनी पसंदीदा डिलीवरी तारीख (आज से 3 दिन तक, रविवार को छोड़कर) "
            "और समय स्लॉट (सुबह, दोपहर या शाम) बताएं।"
        ),
        "ta": (
            "நிச்சயமாக! தயவுசெய்து உங்களுக்கு வசதியான டெலிவரி தேதி (இன்று முதல் 3 நாட்கள் வரை, ஞாயிறு தவிர) "
            "மற்றும் நேரத்தை (காலை, மதியம் அல்லது மாலை) தெரிவிக்கவும்."
        ),
    },
    "sunday_rejected": {
        "en": (
            "We don't deliver on Sundays. The next available date is {suggested_date}. "
            "Would you like to schedule for {suggested_date} or another day within the next 3 days, and which slot (morning, afternoon, or evening)?"
        ),
        "hinglish": (
            "Hum Sunday ko delivery nahi karte. Agli available date {suggested_date} hai. "
            "Kya aap {suggested_date} ya agle 3 din mein koi aur din aur slot (morning, afternoon, ya evening) chunna chahenge?"
        ),
        "hi": (
            "हम रविवार को डिलीवरी नहीं करते हैं। अगली उपलब्ध तारीख {suggested_date} है। "
            "क्या आप {suggested_date} या अगले 3 दिनों में कोई अन्य तारीख और समय (सुबह, दोपहर या शाम) चुनना चाहेंगे?"
        ),
        "ta": (
            "ஞாயிற்றுக்கிழமைகளில் டெலிவரி கிடையாது. அடுத்து கிடைக்கும் தேதி {suggested_date}. "
            "{suggested_date} அல்லது அடுத்த 3 நாட்களில் வேறு தேதி மற்றும் நேரத்தை (காலை, மதியம் அல்லது மாலை) தேர்வு செய்யலாமா?"
        ),
    },
    "date_out_of_window": {
        "en": (
            "We can only reschedule delivery between today and 3 days from now (excluding Sundays). "
            "Please pick a date up to {suggested_date} and a slot (morning, afternoon, or evening)."
        ),
        "hinglish": (
            "Hum sirf aaj se agle 3 din tak (Sunday chhodkar) delivery reschedule kar sakte hain. "
            "Kripya is window mein date (jaise {suggested_date}) aur slot (morning, afternoon, ya evening) batayein."
        ),
        "hi": (
            "हम केवल आज से अगले 3 दिनों के भीतर (रविवार को छोड़कर) डिलीवरी शेड्यूल कर सकते हैं। "
            "कृपया इस अवधि में कोई तारीख (जैसे {suggested_date}) और समय (सुबह, दोपहर या शाम) चुनें।"
        ),
        "ta": (
            "இன்று முதல் அடுத்த 3 நாட்களுக்குள் (ஞாயிறு தவிர) மட்டுமே டெலிவரியை திட்டமிட முடியும். "
            "தயவுசெய்து {suggested_date} போன்ற ஒரு தேதி மற்றும் நேரத்தை (காலை, மதியம் அல்லது மாலை) தெரிவிக்கவும்."
        ),
    },
    "ask_address": {
        "en": "Please share your full updated address including a nearby landmark and 6-digit pincode.",
        "hinglish": "Kripya apna naya poora address, paas ka landmark aur 6-digit pincode bhejein.",
        "hi": "कृपया अपना नया पूरा पता, नजदीकी लैंडमार्क और 6 अंकों का पिनकोड साझा करें।",
        "ta": "தயவுசெய்து உங்கள் புதிய முழு முகவரி, அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடை பகிரவும்.",
    },
    "ask_landmark": {
        "en": "Thanks! Could you also share a nearby landmark (e.g., near Metro station, temple, or shop) so our courier can find you easily?",
        "hinglish": "Dhanyavaad! Kripya ek paas ka landmark bhi batayein (jaise mandir, metro station ya shop ke paas) taaki courier aasani se pahunch sake.",
        "hi": "धन्यवाद! कृपया कोई नजदीकी लैंडमार्क भी बताएं (जैसे मंदिर, मेट्रो स्टेशन या दुकान के पास) ताकि कूरियर आसानी से पहुँच सके।",
        "ta": "நன்றி! கூரியர் எளிதாகக் கண்டறிய அருகிலுள்ள ஒரு அடையாளத்தையும் (உதாரணம்: கோவில், கடை, மெட்ரோ) தெரிவிக்கவும்.",
    },
    "invalid_pincode": {
        "en": "That pincode doesn't look valid. Please share a valid 6-digit Indian pincode.",
        "hinglish": "Yeh pincode valid nahi lag raha. Kripya sahi 6-digit Indian pincode bhejein.",
        "hi": "यह पिनकोड सही नहीं लग रहा है। कृपया एक मान्य 6 अंकों का भारतीय पिनकोड भेजें।",
        "ta": "இந்த பின்கோடு சரியாக இல்லை. தயவுசெய்து சரியான 6 இலக்க பின்கோடை அனுப்பவும்.",
    },
    "unserviceable_pincode": {
        "en": "Sorry, pincode {pincode} is currently not serviceable. Please share an alternate serviceable 6-digit pincode, or reply cancel to return the order.",
        "hinglish": "Maaf kijiye, pincode {pincode} par abhi delivery service available nahi hai. Kripya koi doosra serviceable 6-digit pincode dein, ya order return karne ke liye cancel likhein.",
        "hi": "क्षमा करें, पिनकोड {pincode} पर अभी डिलीवरी सेवा उपलब्ध नहीं है। कृपया कोई दूसरा 6 अंकों का पिनकोड दें, या ऑर्डर वापस करने के लिए रद्द करें।",
        "ta": "மன்னிக்கவும், {pincode} பின்கோடுக்கு தற்போது டெலிவரி சேவை இல்லை. தயவுசெய்து வேறு சேவை உள்ள 6 இலக்க பின்கோடை வழங்கவும் அல்லது ரத்து செய்யவும்.",
    },
    # ------------------------------------------------------------------
    # Confirmation read-backs
    # ------------------------------------------------------------------
    "confirm_reattempt": {
        "en": "Please confirm: reschedule delivery of order {awb} for {date} ({slot}). Reply YES to confirm or tell us if you want a change.",
        "hinglish": "Kripya confirm karein: order {awb} ki delivery {date} ({slot}) ko reschedule karein? Confirm karne ke liye HAAN/YES likhein ya change batayein.",
        "hi": "कृपया पुष्टि करें: ऑर्डर {awb} की डिलीवरी {date} ({slot}) के लिए दोबारा शेड्यूल की जाए? पुष्टि के लिए हाँ/YES लिखें या बदलाव बताएं।",
        "ta": "தயவுசெய்து உறுதிப்படுத்தவும்: ஆர்டர் {awb} டெலிவரியை {date} ({slot}) அன்று மீண்டும் திட்டமிடலாமா? உறுதிப்படுத்த ஆம்/YES எனப் பதிலளிக்கவும்.",
    },
    "confirm_address": {
        "en": "Please confirm the updated delivery address for order {awb}: pincode {pincode}, landmark: {landmark}. Reply YES to confirm or send corrections.",
        "hinglish": "Kripya order {awb} ka naya delivery address confirm karein: pincode {pincode}, landmark: {landmark}. Confirm karne ke liye HAAN/YES likhein.",
        "hi": "कृपया ऑर्डर {awb} का नया डिलीवरी पता पुष्टि करें: पिनकोड {pincode}, लैंडमार्क: {landmark}। पुष्टि के लिए हाँ/YES लिखें।",
        "ta": "ஆர்டர் {awb} புதிய முகவரியை உறுதிப்படுத்தவும்: பின்கோடு {pincode}, அடையாளம்: {landmark}. உறுதிப்படுத்த ஆம்/YES எனப் பதிலளிக்கவும்.",
    },
    "confirm_prepaid": {
        "en": "Please confirm: switch order {awb} to prepaid online payment (we'll send a payment link right after you confirm). Reply YES to confirm.",
        "hinglish": "Kripya confirm karein: order {awb} ko prepaid online payment mein switch karein? Confirm karte hi aapko payment link mil jayega. HAAN/YES likhein.",
        "hi": "कृपया पुष्टि करें: ऑर्डर {awb} को प्रीपेड ऑनलाइन भुगतान में बदला जाए? पुष्टि के तुरंत बाद भुगतान लिंक भेजा जाएगा। हाँ/YES लिखें।",
        "ta": "தயவுசெய்து உறுதிப்படுத்தவும்: ஆர்டர் {awb}-ஐ ப்ரீபெய்டு ஆன்லைன் கட்டணத்திற்கு மாற்றலாமா? உறுதிப்படுத்தியதும் கட்டண இணைப்பு அனுப்பப்படும். ஆம்/YES எனப் பதிலளிக்கவும்.",
    },
    "confirm_rto": {
        "en": "Please confirm: you'd like to cancel and return order {awb} to the sender. Reply YES to confirm, or let us know if you'd prefer a re-attempt.",
        "hinglish": "Kripya confirm karein: aap order {awb} cancel karke wapas bhejna chahte hain? Confirm karne ke liye HAAN/YES likhein, ya re-attempt ke liye batayein.",
        "hi": "कृपया पुष्टि करें: आप ऑर्डर {awb} रद्द करके वापस भेजना चाहते हैं? पुष्टि के लिए हाँ/YES लिखें, या दोबारा डिलीवरी के लिए बताएं।",
        "ta": "தயவுசெய்து உறுதிப்படுத்தவும்: ஆர்டர் {awb}-ஐ ரத்து செய்து திருப்பி அனுப்ப விரும்புகிறீர்களா? உறுதிப்படுத்த ஆம்/YES எனப் பதிலளிக்கவும்.",
    },
    "confirm_not_ordered": {
        "en": "Understood — we won't deliver an order you didn't place. Please confirm once that we should cancel and return order {awb} to the sender. Reply YES to confirm.",
        "hinglish": "Samajh gaye — agar aapne order nahi kiya to hum ise deliver nahi karenge. Kripya ek baar confirm karein ki hum order {awb} cancel karke wapas bhej dein. HAAN/YES likhein.",
        "hi": "समझ गए — यदि आपने यह ऑर्डर नहीं किया है तो हम इसकी डिलीवरी नहीं करेंगे। कृपया एक बार पुष्टि करें कि ऑर्डर {awb} रद्द करके वापस भेज दें। हाँ/YES लिखें।",
        "ta": "புரிந்தது — நீங்கள் ஆர்டர் செய்யாததை நாங்கள் டெலிவரி செய்ய மாட்டோம். ஆர்டர் {awb}-ஐ ரத்து செய்து திருப்பி அனுப்ப ஒருமுறை உறுதிப்படுத்தவும். ஆம்/YES எனப் பதிலளிக்கவும்.",
    },
    # ------------------------------------------------------------------
    # Completion / success messages
    # ------------------------------------------------------------------
    "done_reattempt": {
        "en": "Done! Your delivery for order {awb} is rescheduled for {date} ({slot}). Thank you!",
        "hinglish": "Ho gaya! Aapke order {awb} ki delivery {date} ({slot}) ke liye reschedule ho gayi hai. Dhanyavaad!",
        "hi": "हो गया! आपके ऑर्डर {awb} की डिलीवरी {date} ({slot}) के लिए दोबारा शेड्यूल कर दी गई है। धन्यवाद!",
        "ta": "முடிந்தது! உங்கள் ஆர்டர் {awb} டெலிவரி {date} ({slot}) அன்று மீண்டும் திட்டமிடப்பட்டுள்ளது. நன்றி!",
    },
    "done_address": {
        "en": "Done! Your delivery address for order {awb} has been updated (pincode {pincode}). Thank you!",
        "hinglish": "Ho gaya! Aapke order {awb} ka delivery address update ho gaya hai (pincode {pincode}). Dhanyavaad!",
        "hi": "हो गया! आपके ऑर्डर {awb} का डिलीवरी पता अपडेट कर दिया गया है (पिनकोड {pincode})। धन्यवाद!",
        "ta": "முடிந்தது! உங்கள் ஆர்டர் {awb} முகவரி புதுப்பிக்கப்பட்டுள்ளது (பின்கோடு {pincode}). நன்றி!",
    },
    "done_prepaid": {
        "en": "Done! Order {awb} has been switched to prepaid.{payment_link_clause} Thank you!",
        "hinglish": "Ho gaya! Order {awb} prepaid mein switch ho gaya hai.{payment_link_clause} Dhanyavaad!",
        "hi": "हो गया! ऑर्डर {awb} प्रीपेड में बदल दिया गया है।{payment_link_clause} धन्यवाद!",
        "ta": "முடிந்தது! ஆர்டர் {awb} ப்ரீபெய்டு கட்டணத்திற்கு மாற்றப்பட்டுள்ளது.{payment_link_clause} நன்றி!",
    },
    "done_rto": {
        "en": "Done! Order {awb} has been marked for return to the sender. Thank you for letting us know.",
        "hinglish": "Ho gaya! Order {awb} return ke liye mark kar diya gaya hai. Batane ke liye dhanyavaad.",
        "hi": "हो गया! ऑर्डर {awb} वापस भेजने के लिए दर्ज कर दिया गया है। सूचित करने के लिए धन्यवाद।",
        "ta": "முடிந்தது! ஆர்டர் {awb} திருப்பி அனுப்ப குறிக்கப்பட்டுள்ளது. தெரிவித்ததற்கு நன்றி.",
    },
    "done_opt_out": {
        "en": "You have been opted out of further delivery messages for order {awb}. We will not message you again.",
        "hinglish": "Aapko order {awb} ke aage ke delivery messages se opt-out kar diya gaya hai. Hum dubara message nahi karenge.",
        "hi": "आपको ऑर्डर {awb} के आगे के डिलीवरी संदेशों से ऑप्ट-आउट कर दिया गया है। हम दोबारा संदेश नहीं भेजेंगे।",
        "ta": "ஆர்டர் {awb} குறித்த மேலதிக டெலிவரி செய்திகளிலிருந்து நீங்கள் நீக்கப்பட்டுள்ளீர்கள். மீண்டும் செய்தி அனுப்ப மாட்டோம்.",
    },
    # ------------------------------------------------------------------
    # Safety, handoff, reminders & policy replies
    # ------------------------------------------------------------------
    "reminder": {
        "en": (
            "Friendly reminder: we're still waiting on your delivery preference for order {awb}. "
            "Please reply to reschedule, update your address, switch to prepaid, or cancel."
        ),
        "hinglish": (
            "Reminder: humein abhi bhi aapke order {awb} ki delivery preference ka intezaar hai. "
            "Reschedule, address update, prepaid, ya cancel karne ke liye reply karein."
        ),
        "hi": (
            "अनुस्मारक: हमें अभी भी आपके ऑर्डर {awb} के डिलीवरी विकल्प की प्रतीक्षा है। "
            "कृपया दोबारा शेड्यूल, पता बदलने, प्रीपेड या रद्द करने के लिए उत्तर दें।"
        ),
        "ta": (
            "நினைவூட்டல்: உங்கள் ஆர்டர் {awb} டெலிவரி விருப்பத்திற்காக காத்திருக்கிறோம். "
            "மீண்டும் திட்டமிட, முகவரி மாற்ற, ப்ரீபெய்டு அல்லது ரத்து செய்ய பதிலளிக்கவும்."
        ),
    },
    "ops_handoff": {
        "en": "We haven't heard back, so we've routed order {awb} to our support team for manual review. We will not return your order automatically.",
        "hinglish": "Aapse reply nahi mila, isliye humne order {awb} apni support team ko manual review ke liye bhej diya hai. Order apne aap return nahi hoga.",
        "hi": "आपका उत्तर नहीं मिला, इसलिए हमने ऑर्डर {awb} अपनी सपोर्ट टीम को समीक्षा के लिए भेज दिया है। ऑर्डर अपने आप वापस नहीं भेजा जाएगा।",
        "ta": "உங்களிடமிருந்து பதில் கிடைக்காததால் ஆர்டர் {awb}-ஐ எங்கள் ஆதரவு குழுவுக்கு அனுப்பியுள்ளோம். ஆர்டர் தானாக திருப்பி அனுப்பப்படாது.",
    },
    "close_politely": {
        "en": "We're sorry for the frustration. I'm stepping back and passing order {awb} to a human support specialist who can assist you respectfully.",
        "hinglish": "Asuvidha ke liye maafi chahte hain. Main yeh conversation apni human support team ko de raha hoon jo aapki madad karengi.",
        "hi": "असुविधा के लिए हमें खेद है। मैं इस बातचीत को हमारी सपोर्ट टीम के एक प्रतिनिधि को सौंप रहा हूँ जो आपकी मदद करेंगे।",
        "ta": "சிரமத்திற்கு வருந்துகிறோம். உங்கள் ஆர்டர் {awb}-ஐ எங்கள் மனித ஆதரவு குழுவுக்கு மாற்றுகிறேன்.",
    },
    "redirect": {
        "en": "I can only help with delivery options for order {awb} — reschedule (today to +3 days, no Sundays), update address, switch to prepaid, or cancel.",
        "hinglish": "Main sirf order {awb} ki delivery mein madad kar sakta hoon — reschedule (aaj se 3 din, Sunday nahi), address update, prepaid, ya cancel.",
        "hi": "मैं केवल ऑर्डर {awb} की डिलीवरी में मदद कर सकता हूँ — दोबारा शेड्यूल करना, पता बदलना, प्रीपेड भुगतान या रद्द करना।",
        "ta": "ஆர்டர் {awb} டெலிவரி விருப்பங்களில் மட்டுமே என்னால் உதவ முடியும் — மீண்டும் திட்டமிடல், முகவரி மாற்றம், ப்ரீபெய்டு அல்லது ரத்து.",
    },
    "no_promise": {
        "en": "I cannot offer discounts, refunds, or free delivery. I can help reschedule order {awb}, update your delivery address, switch to prepaid, or cancel the order.",
        "hinglish": "Main koi discount, refund, ya free delivery offer nahi kar sakta. Main aapke order {awb} ko reschedule, address update, prepaid switch, ya cancel karne mein madad kar sakta hoon.",
        "hi": "मैं कोई डिस्काउंट, रिफंड या मुफ्त डिलीवरी की पेशकश नहीं कर सकता। मैं ऑर्डर {awb} को दोबारा शेड्यूल, पता अपडेट, प्रीपेड या रद्द करने में मदद कर सकता हूँ।",
        "ta": "என்னால் தள்ளுபடி, பணம் திரும்பப் பெறுதல் அல்லது இலவச டெலிவரி வழங்க முடியாது. ஆர்டர் {awb}-ஐ மீண்டும் திட்டமிட, முகவரி மாற்ற, ப்ரீபெய்டு அல்லது ரத்து செய்ய உதவ முடியும்.",
    },
    "human_handoff": {
        "en": "Of course! I've escalated order {awb} to our support team. A human specialist will take over shortly.",
        "hinglish": "Bilkul! Maine order {awb} apni support team ko escalate kar diya hai. Jaldi hi ek human specialist aapki madad karenge.",
        "hi": "बिल्कुल! मैंने ऑर्डर {awb} अपनी सपोर्ट टीम को भेज दिया है। जल्द ही एक प्रतिनिधि आपसे जुड़ेंगे।",
        "ta": "நிச்சயமாக! ஆர்டர் {awb}-ஐ எங்கள் ஆதரவு குழுவுக்கு அனுப்பியுள்ளேன். விரைவில் ஒரு பிரதிநிதி உதவுவார்.",
    },
    "brand_action_disabled": {
        "en": "That option isn't enabled for {brand} order {awb}. Please choose another available option or ask to speak with support.",
        "hinglish": "Yeh option {brand} order {awb} ke liye available nahi hai. Kripya koi aur option chunein ya support se baat karne ke liye kahein.",
        "hi": "यह विकल्प {brand} ऑर्डर {awb} के लिए उपलब्ध नहीं है। कृपया कोई अन्य विकल्प चुनें या सपोर्ट से बात करने को कहें।",
        "ta": "இந்த விருப்பம் {brand} ஆர்டர் {awb}-க்கு இல்லை. வேறு விருப்பத்தைத் தேர்வு செய்யவும் அல்லது ஆதரவு குழுவுடன் பேசக் கேட்கவும்.",
    },
    "deny_prompt": {
        "en": "No problem, I didn't submit that. What would you like to do with order {awb} instead — reschedule, update address, switch to prepaid, or cancel?",
        "hinglish": "Koi baat nahi, maine submit nahi kiya. Aap order {awb} ke liye kya karna chahenge — reschedule, address update, prepaid, ya cancel?",
        "hi": "कोई बात नहीं, मैंने सबमिट नहीं किया। आप ऑर्डर {awb} के लिए क्या करना चाहते हैं — दोबारा शेड्यूल, पता बदलना, प्रीपेड या रद्द करना?",
        "ta": "பரவாயில்லை, நான் சமர்ப்பிக்கவில்லை. ஆர்டர் {awb}-க்கு என்ன செய்ய விரும்புகிறீர்கள் — மீண்டும் திட்டமிட, முகவரி மாற்ற, ப்ரீபெய்டு அல்லது ரத்து?",
    },
}


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def normalize_lang(lang: str | None) -> str:
    if not lang:
        return "en"
    low = lang.strip().lower()
    if low in SUPPORTED_LANGS:
        return low
    if low in ("hindi", "hi-in"):
        return "hi"
    if low in ("tamil", "ta-in"):
        return "ta"
    if low in ("hi-latn", "hing"):
        return "hinglish"
    return "en"


def format_payment_link_clause(payment_link: str | None, lang: str) -> str:
    if not payment_link:
        return ""
    norm = normalize_lang(lang)
    if norm == "hinglish":
        return f" Payment link: {payment_link}"
    if norm == "hi":
        return f" भुगतान लिंक: {payment_link}"
    if norm == "ta":
        return f" கட்டண இணைப்பு: {payment_link}"
    return f" Payment link: {payment_link}"


def render(key: str, lang: str = "en", **kwargs: Any) -> str:
    norm_lang = normalize_lang(lang)
    entry = TEMPLATES.get(key)
    if entry is None:
        entry = TEMPLATES.get("redirect", {})
    template_str = entry.get(norm_lang) or entry.get("en") or ""

    # Convenience helper for done_prepaid
    if "payment_link_clause" not in kwargs:
        kwargs["payment_link_clause"] = format_payment_link_clause(kwargs.get("payment_link"), norm_lang)

    # Supply clean defaults for common optional fields
    safe_kwargs = _SafeDict(kwargs)
    if "name" not in safe_kwargs or not safe_kwargs["name"]:
        safe_kwargs["name"] = "Customer"
    if "brand" not in safe_kwargs or not safe_kwargs["brand"]:
        safe_kwargs["brand"] = "Dellivery Partner"
    if "awb" not in safe_kwargs or not safe_kwargs["awb"]:
        safe_kwargs["awb"] = ""
    if "landmark" not in safe_kwargs or not safe_kwargs["landmark"]:
        safe_kwargs["landmark"] = "provided"

    # Format safely even if a key wasn't passed
    return Formatter().vformat(template_str, (), safe_kwargs).strip()
