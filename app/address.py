"""Reads house, landmark and pincode from a message with plain code.

The AI never sees an address: parse() also returns the message with the address taken out.
"""
import re
import unicodedata

CITY_BY_PIN = {"110": "Delhi", "400": "Mumbai", "560": "Bengaluru", "600": "Chennai", "641": "Coimbatore",
               "500": "Hyderabad", "411": "Pune", "226": "Lucknow", "800": "Patna", "302": "Jaipur"}

PIN_WORD = r"(?:pin\s*-?\s*code|postal code|zip code|\bpin\b|पिन\s*कोड|पिन|பின்\s*கோடு|பின்\s*கோட்|பின்)"
PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
# words that show a piece of text is a place
PLACE = re.compile(
    r"\b(?:flat|house|h\.?\s?no|door|plot|floor|block|tower|apartments?|apts?|villa|lane|street|road|rd|marg|nagar|"
    r"colony|sector|layout|enclave|extension|society|chowk|gali|galli|makaan|makan|mohalla|cross|phase|building|"
    r"residency|vihar|puram|salai|theru|veedu)\b|"
    r"मकान|फ्लैट|फ़्लैट|गली|नगर|कॉलोनी|कालोनी|रोड|सेक्टर|मोहल्ला|प्लॉट|मार्ग|अपार्टमेंट|विहार|"
    r"வீடு|வீட்டு|தெரு|நகர்|சாலை|காலனி|பிளாட்|ஃப்ளாட்|கதவு|மனை|அபார்ட்மெண்ட்", re.I)
LANDMARK_BEFORE = re.compile(
    r"(?:\b(near(?:\s?by)?(?:\s+to)?|close to|opp(?:osite)?\.?|behind|beside|next to|in front of|"
    r"landmark(?:\s+(?:is|hai))?)\b|(लैंडमार्क|लैण्डमार्क|லேண்ட்மார்க்|அடையாளம்))\s*[:\-]?\s*(?:is\s+)?(.+)", re.I)
LANDMARK_AFTER = re.compile(
    r"(.+?)\s+(?:(?:ke|k)\s+(?:paas|pass|pas|samne|saamne|peeche|piche|bagal|nazdeek|najdik)\b|"
    r"के\s+(?:पास|सामने|पीछे|बगल|नज़दीक|नजदीक|निकट)|அருகில்|அருகே|பக்கத்தில்|எதிரில்|எதிரே|பின்னால்|"
    r"(?:pakkathula|pakkathil|arugil|ethirla)\b)", re.I)
# small words around an address: "my address is ...", "... hai"
FILLER = set("""the my our full new correct right complete actual exact updated mera meri naya sahi pura poora address addr
pata hai h is it its it's this here yeh ye please pls sorry to deliver at note update and aur so ok okay yes haan
मेरा मेरी सही नया पूरा पता है हैं यह ये और कृपया என் எனது சரியான புதிய முழு முகவரி இது மற்றும் near landmark""".split())
# a piece with one of these and no house or street in it is talk, not address
TALK = set("""wrong missing incomplete incorrect galat adhura change update sorry come deliver send want tomorrow today
morning evening afternoon kal parso aaj subah shaam sham dopahar bhej bhejo aao aana jao chahiye call yes no haan nahi
not i you we thanks thank please correct sahi theek ok okay hello hi monday tuesday wednesday thursday friday saturday
sunday night anytime
गलत अधूरा गायब कल परसों आज सुबह शाम दोपहर भेज भेजिए आइए चाहिए माफ़ माफ कीजिए हाँ हां नहीं धन्यवाद
தவறு தவறானது இல்லை நாளை இன்று காலை மாலை மதியம் வாருங்கள் அனுப்புங்கள் மன்னிக்கவும் வேண்டும் ஆம் சரி நன்றி""".split())


def ascii_digits(text):
    return "".join(str(unicodedata.digit(c)) if c.isdigit() and unicodedata.digit(c, None) is not None else c
                   for c in text)


def _words(piece):
    return [w.strip(" .:-!?()\"'") for w in piece.lower().split()]


def _trim(piece):
    words = piece.strip(" .:-,").split()
    clean = lambda w: w.lower().strip(" .:-,!()")
    while words and clean(words[0]) in FILLER:
        words.pop(0)
    while words and clean(words[-1]) in FILLER:
        words.pop()
    return " ".join(words).strip(" .:-,")


def _find_pincode(text, asked, is_place):
    """Return (pincode, bad_pincode, text without it)."""
    joiner = r"(?:\s*(?:is|hai|no\.?|number|है|नंबर|எண்))?\s*[:\-=]?\s*"
    m = (list(re.finditer(rf"(?:{PIN_WORD}{joiner})?(?<!\d)(\d{{3}}[\s-]?\d{{3}})(?!\d)", text, re.I)) or [None])[-1]
    if m:
        pin = re.sub(r"\D", "", m[1])
        return (pin, None, text.replace(m[0], ", ")) if pin[0] != "0" else (None, pin, text.replace(m[0], ", "))
    m = re.search(rf"{PIN_WORD}{joiner}(\d+)", text, re.I)
    if not m and (is_place or asked):
        m = re.search(r"(?<![\d/-])(\d{5}|\d{7,9})(?!\d)", text)
    if not m and asked:
        m = re.search(r"(?<!\d)(\d{2,9})(?!\d)", text)
    if m:
        return None, m[1], text.replace(m[0], ", ")
    return None, None, text


def parse(text, asked=None):
    """asked = the address part we asked for last: 'line1', 'landmark', 'pincode' or None.

    Returns (parts, safe_text). parts is {} when the message holds no address.
    """
    text = PHONE.sub(" ", ascii_digits(text))
    is_place = bool(PLACE.search(text))
    pin, bad_pin, rest = _find_pincode(text, asked == "pincode", is_place)
    says_landmark = re.search(r"landmark|लैंडमार्क|லேண்ட்மார்க்", text, re.I)
    if not (pin or bad_pin or says_landmark or asked or (is_place and re.search(r"\d", text))):
        return {}, text

    house, landmark, talk = [], None, []
    pieces = re.split(r"[,;\n।|]+|(?<!\bno)(?<!\brd)(?<!\bst)(?<!\b\w)(?<!\bopp)[.!?]+(?:\s+|$)", rest, flags=re.I)
    for piece in filter(None, (p.strip() for p in pieces)):
        label, colon, value = piece.partition(":")
        if colon and value.strip() and not re.search(r"\d", label) and not PLACE.search(label) \
                and not LANDMARK_BEFORE.search(piece):
            piece = value.strip()  # "New one: 45, Lake View Road"
        place = PLACE.search(piece) or (re.search(r"\d", piece) and not re.search(
            r"\b\d{1,2}\s*(?:am|pm|baje|o'?clock|days?|din)\b|बजे|दिन|மணி|நாள்", piece, re.I))
        words = _words(piece)
        before, after = LANDMARK_BEFORE.search(piece), LANDMARK_AFTER.search(piece)
        complaint = any(w in TALK for w in words)
        if before and not (complaint and not place and not says_landmark):
            head = _trim(piece[:before.start()])
            if head:
                house.append(head)
            word = (before[1] or "").lower()
            landmark = _trim(before[3])
            if word.startswith(("opp", "behind")):
                landmark = f"{'Opposite' if word.startswith('opp') else 'Behind'} {landmark}"
        elif after and not complaint:
            found = _trim(after[1])
            split = re.match(rf"(.*(?:{PLACE.pattern})(?:\s+\d+)?)\s+(.+)", found, re.I)
            if split and re.search(r"\d", split[1]):  # "12 MG Road SBI ATM ke paas"
                house.append(_trim(split[1]))
                found = _trim(split[2])
            landmark = found
        elif complaint and not re.search(r"\d", piece):
            talk.append(piece)
        elif complaint and not place:
            talk.append(piece)
        elif _trim(piece):
            house.append(_trim(piece))

    city = next((h for h in house if h.lower() in {c.lower() for c in CITY_BY_PIN.values()}), None)
    house = [h for h in house if h != city]
    parts = {"pincode": pin, "bad_pincode": bad_pin, "landmark": landmark}
    line = ", ".join(house)
    if asked == "landmark" and line and not landmark and not pin and not bad_pin:
        parts["landmark"] = line
    elif re.search(r"\d", line) or (asked == "line1" and is_place):
        parts["line1"] = line
    elif line and (pin or bad_pin or landmark):
        parts["area"] = line  # street without a house number: we still have to ask
    parts = {k: v for k, v in parts.items() if v}
    if not parts:
        return {}, text
    return parts, ". ".join(talk + ["[ADDRESS]"])
