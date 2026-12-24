"""Arabic wording of amounts and areas for the printed contract."""

to_19_ar = (
    "صفر",
    "واحد",
    "اثنان",
    "ثلاثة",
    "أربعة",
    "خمسة",
    "ستة",
    "سبعة",
    "ثمانية",
    "تسعة",
    "عشرة",
    "أحد عشر",
    "اثنا عشر",
    "ثلاثة عشر",
    "أربعة عشرة",
    "خمسة عشر",
    "ست عشرة",
    "سبعة عشر",
    "ثمانية عشر",
    "تسعة عشر",
)

tens_ar = (
    "",
    "",
    "عشرون",
    "ثلاثون",
    "أربعون",
    "خمسون",
    "ستون",
    "سبعون",
    "ثمانون",
    "تسعون",
)

hund_ar = (
    "",
    "",
    "مئتان",
    "ثلاثمائة",
    "اربعمائة",
    "خمسمائة",
    "ستمائة",
    "سبعمائة",
    "ثمانمئة",
    "تسعمائة",
)

def convert_less_100(number):
    if number <= 19:
        number = int(number)
        return to_19_ar[number]
    elif number < 100:
        ten = number / 10
        rest = number % 10
        if rest != 0:
            rest = int(rest)
            ten = int(ten)
            return to_19_ar[rest] + " و " + tens_ar[ten]
        else:
            rest = int(rest)
            ten = int(ten)
            return tens_ar[ten]

def convert_less_1000(number):
    hund = number // 100
    rest = number % 100
    rest = int(rest)
    hund = int(hund)

    if hund == 0:
        hund_text = ""
    elif hund == 1:
        hund_text = "مئة"
    elif hund < 10:
        hund_text = hund_ar[hund]
    else:
        hund_text = convert_less_1000(hund) + " مئة "
    if rest != 0:
        if hund_text != "":
            hund_text = hund_text + " و " + convert_to_ar(rest)
        else:
            hund_text = convert_to_ar(rest)
    return hund_text

def convert_less_10000(number):
    thous = number // 1000
    rest = number % 1000
    if thous == 0:
        thous_text = ""
    elif thous == 1:
        thous_text = "الف"
    elif thous == 2:
        thous_text = "الفان"
    elif thous <= 10:
        thous_text = convert_less_100(thous) + "آلاف"
    else:
        thous_text = convert_less_1000(thous) + " الف "
    if rest != 0:
        if thous_text != "":
            thous_text = thous_text + " و " + convert_to_ar(rest)
        else:
            thous_text = convert_to_ar(rest)
    return thous_text

def convert_less_billion(number):
    million = number // 1000000
    rest = number % 1000000
    if million == 1:
        million_text = "مليون"
    elif million == 2:
        million_text = "مليونين"
    elif million <= 10:
        million_text = convert_less_100(million) + " " + "ملايين"
    else:
        million_text = convert_less_1000(million) + " " + "مليون"
    if rest != 0:
        million_text = million_text + " و " + convert_to_ar(rest)
    return million_text

def convert_over_billion(number):
    million = number // 1000000000
    rest = number % 1000000000
    if million == 1:
        million_text = "مليار"
    elif million == 2:
        million_text = "مليارين"
    elif million <= 10:
        million_text = convert_less_100(million) + " " + "مليارات"
    else:
        million_text = convert_less_1000(million) + " " + "مليار"
    if rest != 0:
        million_text = million_text + " و " + convert_to_ar(rest)
    return million_text

def convert_to_ar(number):
    if number < 100:
        return convert_less_100(number)
    elif number < 1000 and number >= 100:
        return convert_less_1000(number)
    elif number < 1000000 and number >= 1000:
        return convert_less_10000(number)
    elif number < 1000000000 and number >= 1000000:
        return convert_less_billion(number)
    else:
        return convert_over_billion(number)

def amount_to_text_ar(number, currency):
    parts = ("%.2f" % (number or 0.0)).split(".")
    start_word = convert_to_ar(abs(int(parts[0])))

    if start_word == "واحد":
        currenc = "جنيها"
    elif start_word in [
        "ثلاثة",
        "أربعة",
        "خمسة",
        "ستة",
        "سبعة",
        "ثمانية",
        "تسعة",
        "عشرة",
    ]:
        currenc = "جنيهات"
    else:
        currenc = "جنيها"
    end_word = convert_to_ar(int(parts[1]))
    cents_number = int(parts[1])
    cents_name = (cents_number > 1) and " قرشا " or " قرشا "
    final_result = start_word + " " + currenc + " و " + end_word + " " + cents_name
    return final_result


def amount_to_text_ar_area(number):
    parts = ("%.2f" % (number or 0.0)).split(".")
    if parts:
        start_word = convert_to_ar(abs(int(parts[0])))

        if start_word == "واحد":
            currenc = "مترا"
        elif start_word in [
            "ثلاثة",
            "أربعة",
            "خمسة",
            "ستة",
            "سبعة",
            "ثمانية",
            "تسعة",
            "عشرة",
        ]:
            currenc = "امتار"
        else:
            currenc = "امتار"
        end_word = convert_to_ar(int(parts[1]))
        final_result = start_word + " " + currenc
        return final_result
