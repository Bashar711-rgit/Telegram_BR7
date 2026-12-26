#!/usr/bin/env python3
"""
request_frame.py — v20.2.0: إطار الطلب («مَن يخدم مَن؟»).

المشكلة التي يحلها
------------------
المحرك يقيس *وجود* كلمة طلب وكلمة أكاديمية، ولا يقرأ العلاقة بينهما. لذلك
كانت هذه الأزواج تأخذ الدرجة نفسها تقريباً:

    «ابي احد يحل لي الواجب»   (طلب)   ×   «تبون احد يحل لكم الواجب»  (إعلان)
    «اللي يقدر يحل واجب يكلمني» (طلب)  ×   «اللي يبي حل واجب يكلمني»  (إعلان)
    «ابي احد يشرح لي الاحصاء» (طلب)   ×   «ابي احذف ماده الاحصاء»    (فعل ذاتي)

الفرق ليس في الكلمات بل في تصريف الفعل والضمير: مَن الفاعل، ومَن المستفيد،
ومَن صاحب الحاجة. هذه الطبقة تستخرج ذلك من شكل الكلمة (سابقة المضارع +
الجذع + اللاحقة) ثم تعيد دوراً واحداً للرسالة:

    request    المتكلم يحتاج من يخدمه          strength 1..3
    offer      المتكلم يعرض/يحيل إلى خدمة       strength 1..2
    self       المتكلم يريد أن يفعل بنفسه       («ابي اشتري / ابي احذف ماده»)
    info       سؤال عن معلومة أو موعد           («احد يعرف متى الاختبار»)
    chatter    نداء/تمنٍّ بلا أي طلب             («يا ليت الاختبار يتأجل»)
    other      خدمة غير دراسية                  («ابي احد يغسل السياره»)
    ""         لا دليل — يبقى قرار المحرك كما هو

المبادئ
-------
* لا تتخذ قراراً وحدها: ترجع أدلة، والمحرك (filter_engine) يدمجها بدرجاته.
* جذوع الأفعال تأتي من keywords.json (action_verbs/templates) فتتوسع معه؛
  الثوابت هنا كلمات وظيفية مغلقة (ضمائر، موصولات، أدوات) لا قاموس مواضيع.
* المدخل نص مطبَّع من EnhancedFilter._clean — لا تطبيع هنا.
* نقية وفشل-آمنة: أي خطأ ⇒ إطار فارغ ⇒ سلوك المحرك السابق.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Dict, Final, FrozenSet, List, Optional, Set, Tuple

# ─────────────────────────────────────────────────────────────────────────────
# الكلمات الوظيفية (مغلقة) — مطبّعة: ا/ه/ي
# ─────────────────────────────────────────────────────────────────────────────


def _s(words: str) -> FrozenSet[str]:
    return frozenset(words.split())


# حاجة المتكلم نفسه (أنا/نحن)
NEED_SELF: Final = _s(
    "ابي ابغي ابغا ابا ابيه ابيها ابغاها احتاج احتاجها محتاج محتاجه محتاجين محتاجتها "
    "اريد اريده نريد نبي نبغي نبغا نحتاج ودنا بدي بدنا عايز عايزه عاوز عاوزه ادور بدور ندور "
    "يبيلي يبيلنا بغيت باغي باغيه باغين اشتي اطلب نطلب مطلوب ناقصني يلزمني"
)
# رغبة أضعف: تصير طلباً فقط إن تبعها منفّذ («ودي احد يشرح») لا وحدها
WISH: Final = _s("ودي نفسي ياليت ليت ياريت اتمني نتمني حاب حابه")
# حاجة المخاطَب (أنت/أنتم) — لا يقولها طالب عن نفسه
NEED_YOU_SG: Final = _s("تبي تبين تبغي تبغين تبغا تحتاج تحتاجين تريد تريدين تدور تدورين بدك")
NEED_YOU_PL: Final = _s("تبون تبغون تحتاجون تريدون تدورون بدكم")
# حاجة الغائب — تصف المتكلم عبر قريب («اختي تحتاج») أو جمهوراً («اللي يحتاج»)
NEED_THIRD: Final = _s(
    "يبي يبغي يبغا يريد يحتاج يدور يبون يبغون يريدون يحتاجون يدورون محتاج محتاجه محتاجين "
    "تبي تبغي تحتاج تدور تريد بحاجه وده ودها ضعيف ضعيفه وضعيف وضعيفه ناقصه"
)
# المتكلم مزوّد: «نوفر لكم مختصين»، «لدينا مدرسين»
_PROVIDES: Final = _s("نوفر اوفر نقدم لدينا يتوفر")
_THIRD_WISH: Final = _s("حاب حابه حابين يرغب راغب")
KIN: Final = _s(
    "اختي اخوي اخي اخواني خواتي ولدي بنتي عيالي اولادي بناتي ابني زوجتي زوجي امي ابوي خالي عمي "
    "صديقي صديقتي زميلي زميلتي خوي صاحبي صاحبتي قريبي قريبتي"
)
# منفّذ غير معيّن: «احد/مين/شخص...»
INDEF: Final = _s("احد حد حدا احدا مين منو مينو شخص واحد وحده طالب طالبه")
REL: Final = _s("اللي الي الذي التي")
UNIVERSAL: Final = _s("اي كل لكل لاي للي لمن كلمن")
# قدرة/صفة تجعل «احد ...» سؤالاً عن منفّذ
ABILITY: Final = _s(
    "يقدر تقدر يقدرون يعرف تعرف يعرفون بيعرف بيقدر بتعرف بتقدر ايعرف ايقدر يستطيع يفهم تفهم "
    "فاهم فاهمه فاضي فاضيه مستعد مستعده ممكن"
)
SKILLED: Final = _s(
    "فاهم فاهمه شاطر شاطره متمكن متمكنه متخصص متخصصه مختص مختصه خبير خبيره ضليع يفهم تفهم "
    "تخصصه تخصصها ممتاز كويس"
)
# أسماء من يُطلب للخدمة (تُكمَّل من templates.expert)
PROVIDER_BASE: Final = _s(
    "مدرس مدرسه معلم معلمه خصوصي خصوصيه مختص مختصه متخصص متخصصه مترجم مترجمه مصمم مصممه "
    "مبرمج مبرمجه مدقق محلل تيوتر مدرسين مدرسات معلمين معلمات"
)
# تخصص بلا مجال: «مصمم ديكور»، «مختص تغذيه» — لا يحمل موضوعاً دراسياً بنفسه
_ANY_FIELD: Final = _s("مصمم مصممه مختص مختصه متخصص متخصصه محلل")
# «دكتور/استاذ/مهندس» أدوار جامعية وطبية — ليست دليلاً على طلب خدمة
_NOT_PROVIDER: Final = _s("دكتور استاذ مهندس كاتب مراجع موجه معيد مدرب فاهم شاطر متمكن محترف خبير")

SEEK: Final = _s(
    "رشحوا رشحولي رشحو رشح ترشحون دلوني دلونا دلني يدلني انصحوني انصحني تنصحوني تنصحون ارشدوني "
    "تعرفون تعرفين القي الاقي نلاقي احصل نلقي جرب جربتوا جربتو"
)
NEGATORS: Final = _s("ما مو مش لا لم لن مب ماني مانيب ليس غير بدون محد وما ومو ولا فما ولم")
EXIST: Final = _s("فيه يوجد عندكم عندك متوفر")
THANKS: Final = _s("مشكورين مشكور مشكوره شكرا تسلمون")
# ما يفصل الطلب عن رأس الاسم المطلوب: «ابي له مدرس»، «رشحوا لي مدرسه»
_FILLER: Final = _s("لي لنا له لها لهم علي عن اي شي والله ضروري عاجل بسرعه الان اقرب افضل احسن")
FOUND: Final = _s("لقيت لقينا حصلت حصلنا وجدت لقيته لقيتها جاني ساعدني جربت")
_CONDITION: Final = _s("اذا لو")
# ما يسبق فعل المتكلم فيجعله وصفاً/عجزاً/نية لا عرضاً: «كيف احل»، «ما عرفت اسوي»
GOVERNORS: Final = NEED_SELF | WISH | NEGATORS | _s(
    "كيف شلون كيفيه طريقه اقدر نقدر اعرف نعرف قادر قادره عارف عارفه عرفت قدرت فهمت لحقت حاولت احاول "
    "عجزت وقت لازم قاعد قاعده جالس جالسه كنت كنا بديت ابدا نبدا عشان علشان اني اننا قبل بعد لين حتي لما "
    "يوم وانا خلوني خلونا ممكن مفروض المفروض عيزت اعجز نسيت تعبت طفشت كسلان اخلص متي وين وش ايش شنو شو"
)
LEARN: Final = _s("كيف شلون كيفيه")
_HOW: Final = _s("كيف شلون وش ايش شنو شو")
_SETTLE: Final = _s("ضبط ضبطت ضابط ضابطه راضي راضيه")
FAILED: Final = _s(
    "فهمت افهم فاهم فاهمه فاهمين عرفت اعرف عارف عارفه قدرت اقدر قادر قادره استطع استوعبت مستوعب ضبط ضبطت ضابط ضابطه لحقت "
    "فهمنا نفهم عرفنا نعرف قدرنا نقدر استوعبنا لحقنا راضي راضيه"
)
_COMPREHEND: Final = _s("فهمت افهم فاهم فاهمه فاهمين فهمنا نفهم استوعبت مستوعب استوعبنا")
STRUGGLE: Final = _s("ضايع ضايعه تايه تايهه متوهق متورط متورطه طحت عجزت عيزت مزنوق محاصره واقف واقفه")
HELP_NOUN: Final = _s("مساعده فزعه معاونه توضيح")
# مورد دراسي يُطلب مباشرة («بنات ملخص الاحصاء؟»)
RESOURCE: Final = _s(
    "ملخص ملخصات تلخيص شرح شروحات حل حلول تجميعات نماذج نموذج سلايدات ملزمه ملازم مذكره مراجع مثال "
    "امثله كتاب مساعده فزعه بحث بحوث تقرير واجب واجبات مشروع عرض بوربوينت"
)
# وحدة دراسية يُطلب حلها/شرحها: «ابي حل كتاب الاحياء»، «ممكن شرح الدرس»
STUDY_UNIT: Final = _s(
    "كتاب كتب فصل فصول اسيله سوال تمارين تمرين صفحه صفحات وحده درس دروس ماده منهج واجب واجبات كويز "
    "حصه حصص اختبار اختبارات اسايمنت تكليف مساله مسايل معادله معادلات"
)
# عمل جاهز يُطلب باسمه: «احتاج بحث»، «ابي بوربوينت» (لا «كتاب» الذي يُشترى)
DELIVERABLE: Final = _s(
    "بحث بحوث تقرير تقارير بوربوينت برزنتيشن بروجكت ريبورت ملخص تلخيص بوستر اسايمنت مقال ترجمه تدقيق"
)
_PLEASE: Final = _s("سمحت سمحتوا سمحتو سمحتي")
POLITE: Final = _PLEASE | _s("ممكن امكن عندكم")
URGENT: Final = _s("ضروري عاجل مستعجل مستعجله بسرعه")
WORK_ITEM: Final = _s("واجب واجبات بحث بحوث مشروع مشاريع تقرير تقارير رساله اسايمنت تكليف عرض بوربوينت")
MATERIAL: Final = _s(
    "ملخص ملخصات تلخيص شرح شروحات حل حلول تجميعات نماذج نموذج سلايدات ملزمه ملازم مذكره مراجع امثله كتاب مساعده فزعه"
)
# اسم يحدد الموضوع؛ «الحل/الشرح/المساعده» أسماء أفعال لا تحدده («يساعدني بالحل»)
STUDY_NOUN: Final[FrozenSet[str]] = (RESOURCE | STUDY_UNIT | WORK_ITEM) - _s(
    "حل حلول شرح شروحات مساعده فزعه مثال امثله"
)
# مهمة يحددها ما حولها: «عندي ملف» (بين يدي المتكلم)، «طلب جامعي / شغل جامعه»
_OPEN_TASK: Final = _s("ملف ملفات")
_VAGUE_TASK: Final = _s("طلب طلبات شغل عمل مهمه مهام")
_CAMPUS: Final = _s("جامعي جامعيه جامعه دراسي دراسيه مدرسي مدرسيه")
_ON_IT: Final = _s("عليه عليها عليهم فيه فيها فيهم")
WH: Final = _s("متي وين اين كم هل ايش وش شنو شو ليش لماذا اي موعد اخر اذا ان انه")
_WHEN_WHERE: Final = _s("متي وين اين كم هل")
_ASK_WHICH: Final = _s("وش ايش شنو شو من مين منو")
_BEST: Final = _s("احسن افضل رقم")
_LOOKUP: Final = _s("ايميل رقم حساب مكان موعد اسم")
_LACK: Final = _s("وقت خلفيه فكره خبره")
PRICE_ASK: Final = _s("سعر السعر تطلب تطلبون تاخذ تاخذون ياخذ ياخذون تكلف يكلف التكلفه تكلفه الساعه بكم")
# أفعال ذاتية: المتكلم يفعل بنفسه — «ابي اشتري / ابي اعرف / ودي اسافر»
SELF_VERBS: Final = _s(
    "اعرف اشتري ابيع احجز اسافر انام اروح ارجع اطلع ادخل احذف اسحب انسحب احول انقل انتقل اغير ابدل اسجل "
    "انجح اتخرج اتزوج استاجر اخذ اجيب العب ارتاح اجلس اشوف اسمع ارفع اداوم اغيب احضر اكل اشرب اركب "
    "اعتذر اسال اتوظف اشتغل اقدم انزل افتح اضيف اعدي اخلص اسلم"
)
# أفعال ذاتية قد تخفي حاجة («ابي اخلص الواجب بكره»): تخفيض درجة لا رفض
SELF_SOFT: Final = _s("اخلص اسلم اقدم انجح اتخرج ارفع اجيب اخذ اشوف احضر اعدي اضيف")
# العجز عنها ليس تعثراً في الدراسة: «ما قدرت احضر المحاضره»
_LIFE_VERBS: Final = SELF_VERBS - _s("اخلص اسلم اقدم انجح اعدي اسال اعرف")
OTHER_VERBS_OK: Final = _s("يدرس يعطي يعطيني يعطينا يبي يبغي")
VOCATIVE: Final = _s("شباب بنات ياشباب يابنات جماعه ياجماعه تكفون تكفي تكفين تكفا فضلكم فضلك")
# أحداث يُحكى عنها ولا تُطلب
EVENT: Final = _s(
    "اختبار اختبارات امتحان امتحانات كويز ميد فاينل محاضره محاضرات دوام جدول درجه درجات معدل تخصص "
    "جامعه كليه تخرج ترم اجازه حضور غياب حرمان دكتور دكتوره شعبه"
)
# شؤون جامعية لا موضوع يُشرح أو يُحل: «ما فهمت نظام الحضور»، «ابي معدل عالي»
CAMPUS_LIFE: Final = _s(
    "دوام جدول درجه درجات معدل تخصص جامعه كليه مدرسه تخرج ترم اجازه حضور غياب حرمان شعبه تسجيل قبول"
)
CAMPUS_PEOPLE: Final = _s("دكتور دكتوره استاذ استاذه طالب طالبه طلاب طالبات")
# أسماء مواد لا يحملها keywords.json مفردةً لأن بعضها كلمات عامة («عربي»، «علوم»).
# تُعدّ دراسية فقط داخل حاجة أو مهمة: «مساعده في الاحياء»، «عندي اختبار عربي»
SUBJECT: Final = _s(
    "احياء علوم عربي فقه توحيد تفسير تجويد قران لغتي نحو بلاغه تسويق ماركتنج ماركتنق حاسب حاسوب جبر "
    "اجتماعيات وطنيات فلسفه منطق استاتيكا ستاتيكا ديناميكا كالكولس فارما باثولوجي"
)
_EXAM: Final = _s("اختبار امتحان كويز كوز ميد ميدتيرم فاينل فاينال اوفرميد")
# مهمة يُقال «عندي …» عنها
_OWN_TASK: Final = WORK_ITEM | DELIVERABLE | _EXAM | _s("بريزنتيشن هوموورك اساينمنت مهمه")
# ما يصاحب المهمة ولا يغيّر معناها: وقت، تحية، صفة، موعد تسليم
_TASK_NEUTRAL: Final = VOCATIVE | URGENT | POLITE | _s(
    "غدا اليوم الليله الان السبت الاحد الاثنين الثلاثا الاربعا الخميس الجمعه يوم يومين ايام "
    "نفس اسبوع الاسبوع هالاسبوع اسبوعين الشهر الجاي الجايه القادم القادمه هذا هذي بعد قبل ساعه ساعتين الساعه الصبح "
    "العصر الظهر المغرب الليل نهايه اول اخر موعد موعده تسليم التسليم تسليمه ديدلاين لازم اسلمه اسلمها ينتهي "
    "صعب صعبه كبير كبيره طويل طويله كثير كثيره مهم مهمه نهاي نهاييه جامعي جامعيه واحد ثاني تخرج ماده مقرر تدريب تعاوني صيفي ميداني "
    "في من ب ل علي السلام سلام عليكم ورحمه وبركاته مرحبا هلا اهلا صباح مسا الخير يا"
)
# أُنجزت أو سيفعلها بنفسه أو يطلب الدعاء: لا يبحث عن أحد
_DONE: Final = _s("خلصت سلمت حليت انهيت كملت سويت كتبت بديت")
_BY_MYSELF: Final = _s("بروح بخلص بذاكر بدرس بنفسي ادعوا ادعو ادعولي ادعي دعواتكم دعواتك دعاكم الدعا يارب رب")
_BLESSING: Final = _s("يعين ييسر يوفق يسهل")
CONTACT: Final = _s(
    "تواصل تواصلوا يتواصل خاص الخاص للخاص بالخاص خاصي راسلني راسلوني يراسلني يكلمني كلمني كلموني يجيني "
    "يجي يرسل يرسلي يرسلني واتس واتساب للتواصل"
)
# «دكتور اسنان» طبيب؛ «دكتور المادة» عضو تدريس
_DOCTOR: Final = _s("دكتور دكتوره طبيب طبيبه")
_MEDICAL: Final = _s("اسنان جلديه جلد عيون اطفال نساء عظام باطنيه باطني نفسي نفسيه تجميل بيطري تغذيه")
_WELCOME: Final = _s("حياكم حياكن ابشروا ابشر ابشري")
_AGENT_TAGS: Final = frozenset({
    "agent_service", "agent_generic", "agent_skilled", "agent_provider", "need_provider", "need_solution", "seek",
})
_SERVICE_TAGS: Final = frozenset({"agent_service", "agent_generic", "imperative", "asked_you"})
# خدمات توصيل/بيع/حمل: ليست خدمة دراسية وإن ذُكر كتاب أو مشروع
_ERRANDS: Final = ("يوصل", "يشتري", "يبيع", "يجيب", "يشيل", "يودي", "يدفع", "يسلف", "يغسل", "ينقل", "يحجز")
REFERRAL: Final = _s("انصحكم انصحك وانصحكم رقمه رقمها حسابه حسابها")
READY: Final = _s("موجود موجوده موجودين حاضر حاضرين جاهز جاهزين متواجد متواجدين")
_SPEAKER: Final = _s("انا احنا حنا نحن")
_REASSURE: Final = re.compile(
    r"(?<!\w)(?:خلها علي|خلها علينا|خلوها علينا|خلوها علي|لا تشيل هم|لا تشيلون هم|لا تتعب نفسك|"
    r"لا تحاتي|لا تحاتون|نحن هنا|تحت امركم|في خدمتكم)"
)
_SELF_TOK: Final = _s("لي لنا معي معنا معاي عني عنا")
_YOU_TOK: Final = _s("لك لكم لج عنك عنكم معك معكم")
_OTHER_TOK: Final = _s("له لها لهم")

# ─────────────────────────────────────────────────────────────────────────────
# التصريف: سابقة المضارع + جذع + لاحقة
# ─────────────────────────────────────────────────────────────────────────────
# السابقة → الشخص: 1 = المتكلم، 3 = غيره («تسوي» هي/أنتِ — كلاهما ليس المتكلم)
_PREFIXES: Final[Tuple[Tuple[str, int], ...]] = (
    ("بن", 1), ("با", 1), ("بي", 3), ("بت", 3), ("اي", 3), ("هي", 3), ("حي", 3), ("هت", 3),
    ("ا", 1), ("ن", 1), ("ي", 3), ("ت", 3),
)
_BENEF: Final[Dict[str, str]] = {
    "لي": "S", "لنا": "S", "ني": "S", "نا": "S",
    "لك": "Y", "لكم": "Y", "لج": "Y", "ك": "Y", "كم": "Y",
    "له": "O", "لها": "O", "لهم": "O",
}


def _suffix_table() -> Dict[str, str]:
    """كل لاحقة مسموحة → المستفيد ("" بلا مستفيد). مثال: «ه»+«لي» ⇒ S."""
    out: Dict[str, str] = {}
    for num in ("", "و", "ون", "وا", "ي", "ين"):
        for obj in ("", "ه", "ها", "هم"):
            out.setdefault(num + obj, "")
            for b, who in _BENEF.items():
                out.setdefault(num + obj + b, who)
    return out


_SUFFIX: Final[Dict[str, str]] = _suffix_table()

# جذوع لازمة غير موجودة بصيغة المضارع في keywords.json
_EXTRA_STEMS: Final = _s("دقق صحح علم جاوب قوي اسس فزع عاون ذاكر وضح")
# مضارع عام لا يدل وحده على خدمة
_ABILITY_STEMS: Final = _s("قدر عرف")
# أفعال يقولها الطالب عن دراسته («ادرس محاسبه»، «افهم») — لا تكون عرضاً إلا بمستفيد مخاطَب
_OWN_STUDY_STEMS: Final = _s("ذاكر وضح درس فهم علم خلص قدم سلم حضر رفع ناقش تابع ضبط رتب عمل فزع قوي نفذ")
# أفعال أكاديمية بطبيعتها: «احد يشرح لي؟» مفهوم بلا اسم مادة
INHERENT_STEMS: Final = _s("شرح حل لخص ترجم درس برمج صحح ذاكر")
# منها ما لا يحتمل معنى غير دراسي («يحل المشكله»، «يدرس بالجامعه» يحتملان)
EXPLICIT_STEMS: Final = _s("لخص ترجم برمج صحح ذاكر")
_IMPERATIVE_SELF: Final = ("ولي", "ولنا", "وني", "ونا", "يني", "ني", "يلي")

_TOKEN_RE: Final = re.compile(r"[\u0621-\u064Aa-z0-9_]+|[،؛,;.!؟?\n:]")
_PUNCT: Final = frozenset("،؛,;.!؟?\n:")
# «مافهمت/مابي/مادري» = «ما فهمت/ما ابي/ما ادري»: النافي الملتصق بأفعال العجز والحاجة
_GLUED_NEG: Final[Dict[str, str]] = {
    "ما" + (w[1:] if w[0] == "ا" else w): w for w in FAILED | NEED_SELF | _s("لقيت حصلت ادري")
} | {"مدري": "ادري"}
_CONTRAST: Final = _s("بس لكن لكنه لكنها")
_POSSESS_YOU: Final = re.compile(
    r"^(?:ب|ل|في|وال|و)?(?:واجب|واجبات|بحث|بحوث|ابحاث|مشروع|مشاريع|تقرير|تقارير|رسالت|رسايل|اطروحت|"
    r"اختبار|اختبارات|دراست|ماد|مادت|مواد|عرض|عروض|تخرج|ترجمت|اسايمنت)(?:ك|كم|كن|ج)$"
)


# كلمات تبدأ بواو/فاء أصلية («فهمت/فاهم/واجب/ودي»): لا تُجرَّد سابقتها
_KNOWN: Final[FrozenSet[str]] = (
    NEED_SELF | WISH | NEED_YOU_SG | NEED_YOU_PL | NEED_THIRD | KIN | INDEF | REL | UNIVERSAL | ABILITY
    | SKILLED | PROVIDER_BASE | SEEK | NEGATORS | FOUND | GOVERNORS | FAILED | STRUGGLE | HELP_NOUN
    | RESOURCE | WORK_ITEM | WH | PRICE_ASK | SELF_VERBS | VOCATIVE | EVENT | CONTACT | READY
)


def _noun(tok: str) -> str:
    """الاسم بلا أداة تعريف/جر: «بالواجب/للواجب/الواجب» → «واجب»."""
    for pre in ("بال", "وال", "هال", "ال", "لل"):
        if tok.startswith(pre) and len(tok) - len(pre) >= 2:
            return tok[len(pre):]
    return tok


def is_subject(tok: str) -> bool:
    return _noun(tok) in SUBJECT or tok[:1] == "ب" and tok[1:] in SUBJECT


def _is_task(toks: List[str], k: int) -> bool:
    """هل الكلمة k عمل/مادة دراسية، بنفسها أو بما يجاورها؟"""
    t = _noun(toks[k])
    if t in STUDY_NOUN:
        return True
    if t in _OPEN_TASK:
        return k > 0 and toks[k - 1] == "عندي"
    if t in _VAGUE_TASK and k + 1 < len(toks):
        nx = toks[k + 1]
        return (_noun(nx) if nx not in _CAMPUS else nx) in _CAMPUS
    return False


def _my_work(tok: str) -> bool:
    """عمل المتكلم نفسه: «مشروعي»، «بحثنا»، «رسالتي»."""
    for suf in ("ي", "نا"):
        base = tok[: -len(suf)]
        if tok.endswith(suf) and (base in WORK_ITEM or (base.endswith("ت") and base[:-1] + "ه" in WORK_ITEM)):
            return True
    return False


def _kin(tok: str) -> bool:
    return tok in KIN or (tok[:1] in "لو" and tok[1:] in KIN)


def _bare(tok: str) -> str:
    """إزالة واو/فاء العطف: «وابي» → «ابي»، مع إبقاء «واجب» و«فهمت» كما هي."""
    return tok[1:] if len(tok) > 3 and tok[0] in "وف" and tok not in _KNOWN else tok


@dataclass(slots=True)
class Frame:
    role: str = ""
    strength: int = 0
    trigger: str = ""
    pos: int = -1            # بداية الدليل في النص
    end: int = -1            # نهايته (لحساب المسافة إلى الاسم الأكاديمي)
    self_benefit: bool = False
    inherent: bool = False   # فعل أكاديمي بطبيعته (يشرح/يحل...)
    need: bool = False       # في الرسالة حاجة صريحة للمتكلم
    names_provider: bool = False      # «مدرس/مصمم/مترجم» مذكور في الإطار
    survives_negation: bool = False   # النافي في الرسالة لا يحكم هذا الطلب
    later_clause: bool = False        # الطلب في بند بعد البند الأول
    study: bool = False               # في الرسالة اسم عمل/مادة دراسية (واجب، ملخص، فصل)
    stuck: bool = False               # عجز («ما فهمت»، «كيف احل»): النافي دليل عليه لا ضده
    explicit: bool = False            # فعل لا يحتمل غير الدراسة («يترجم ملف»)
    seeks_agent: bool = False         # يبحث عن منفّذ («ابي احد»، «من يعرف شخص»، «احتاج مختص»)
    study_need: bool = False          # تعثّر أو «مساعده في …»: يكفيه اسم دراسي ليكون طلباً
    own_task: Optional[Tuple[str, ...]] = None   # «عندي كويز …»: ما بقي في الرسالة بلا تفسير
    serves: bool = False              # المطلوب فعل خدمة («يشرح لنا») لا شخص («دكتور»)
    tags: List[str] = field(default_factory=list)


_EMPTY: Final = Frame()
_PARTIAL_TAGS: Final = frozenset({"grasp", "need_help", "fragment", "learn", "price_ask", "kin_struggles"})
_PLURAL_WORK: Final = _s("واجبات بحوث ابحاث تقارير مشاريع تكاليف عروض رسايل ملخصات")
_OPEN_HEAD: Final = (
    STUDY_NOUN | MATERIAL | RESOURCE | DELIVERABLE | _OWN_TASK | _VAGUE_TASK | _OPEN_TASK | PROVIDER_BASE
    | CAMPUS_PEOPLE | INDEF
)
_OPEN_TASKS: Final = _OPEN_HEAD - INDEF
_AUDIENCE: Final = _s("طلاب طالبات للطلاب للطالبات جميع لجميع")
# كلمات لا تسمّي مطلوباً: «محتاج احد ضروري» بلا موضوع، بخلاف «محتاجه عبايه»
_FUNCTION: Final = NEED_SELF | WISH | INDEF | ABILITY | VOCATIVE | POLITE | URGENT | _FILLER | THANKS | EXIST | HELP_NOUN | _s(
    "من يا هنا موجود الله معي معاي تكرما رجا فضلا خاص ساعدني يساعدني تساعدني يفيدني"
)


class RequestFrameAnalyzer:
    """محلل بلا حالة قابلة للتغيير بعد البناء — آمن بين الخيوط."""

    def __init__(self, keywords: Optional[Dict[str, Any]] = None, normalize=None) -> None:
        norm = normalize or (lambda x: x)
        kw = keywords if isinstance(keywords, dict) else {}
        verbs: Set[str] = set()
        av = kw.get("action_verbs") or {}
        tp = kw.get("templates") or {}
        for src in (av.get("core"), tp.get("action")):
            if isinstance(src, list):
                verbs.update(norm(v).strip() for v in src if isinstance(v, str))
        stems: Set[str] = set(_EXTRA_STEMS)
        for v in verbs:
            if " " in v or len(v) < 3 or v[0] not in "يت":
                continue
            stem = v[1:]
            for suf in ("لي", "ني", "نا"):
                if stem.endswith(suf) and len(stem) - len(suf) >= 2:
                    stem = stem[: -len(suf)]
                    break
            stems.add(stem)
        # «عد» يتطابق مع «بعد/تعد» العامة؛ «قدر/عرف» قدرة لا خدمة
        self._stems: FrozenSet[str] = frozenset(stems - _ABILITY_STEMS - {"عد"})
        self._stem_lens: Tuple[int, ...] = tuple(sorted({len(x) for x in self._stems}, reverse=True))
        experts = {norm(e).strip() for e in (tp.get("expert") or []) if isinstance(e, str)}
        self._providers: FrozenSet[str] = frozenset(
            PROVIDER_BASE | {e for e in experts if e and " " not in e} - _NOT_PROVIDER
        )
        self._verb = lru_cache(maxsize=4096)(self._parse_verb)

    # ── التصريف ──────────────────────────────────────────────────────────
    def _parse_verb(self, tok: str) -> Optional[Tuple[int, str, str]]:
        """«يسويلي» → (3, "سوي", "S")، «نحلها لكم»[0] → (1, "حل", "")، وإلا None."""
        for form in ((tok, tok[1:]) if len(tok) > 4 and tok[0] in "وف" else (tok,)):
            for pre, person in _PREFIXES:
                if not form.startswith(pre):
                    continue
                rest = form[len(pre):]
                for n in self._stem_lens:
                    if len(rest) < n:
                        continue
                    stem = rest[:n]
                    if stem in self._stems:
                        ben = _SUFFIX.get(rest[n:])
                        if ben is not None and not (person == 1 and rest[n:] in ("ي", "ين", "ون", "وا", "و")):
                            return person, stem, ben
                    # «يسوون/تسوولي»: الياء الأخيرة تسقط قبل واو الجماعة
                    if stem.endswith("و") and stem + "ي" in self._stems:
                        ben = _SUFFIX.get(rest[n:])
                        if ben is not None and rest[n:n + 1] == "و":
                            return person, stem + "ي", ben
        return None

    def _is_other_verb(self, nxt: List[str]) -> bool:
        """«احد يغسل / احد يوصلني»: منفّذ لفعل ليس من أفعال الخدمة الدراسية."""
        for t in nxt:
            if t in ABILITY:
                continue
            return (len(t) >= 4 and t[0] == "ي" and t not in _KNOWN and t not in OTHER_VERBS_OK
                    and self._verb(t) is None)
        return False

    def _imperative_to_self(self, tok: str) -> Optional[str]:
        """«ساعدوني/اشرحولي/علموني» → الجذع. أمر للجماعة + مستفيد هو المتكلم."""
        for suf in _IMPERATIVE_SELF:
            if tok.endswith(suf):
                base = tok[: -len(suf)]
                for cand in (base, base[1:] if base.startswith("ا") else base):
                    if cand in self._stems:
                        return cand
        return None

    # ── التحليل ──────────────────────────────────────────────────────────
    def analyze(self, text: str) -> Frame:
        try:
            return self._analyze(text) if text else _EMPTY
        except Exception:  # noqa: BLE001 — فشل-آمن: المحرك يكمل كما كان
            return _EMPTY

    def _analyze(self, text: str) -> Frame:
        clauses: List[Tuple[List[str], List[int]]] = []
        toks: List[str] = []
        poss: List[int] = []
        question = False
        for m in _TOKEN_RE.finditer(text):
            t = m.group(0)
            if t in _PUNCT or t in _CONTRAST:
                question = question or t in "؟?"
                if toks:
                    clauses.append((toks, poss))
                    toks, poss = [], []
                continue
            verb = _GLUED_NEG.get(t) or (_GLUED_NEG.get(t[1:]) if t[0] in "وف" else None)
            if verb is not None:
                toks += ["ما", verb]
                poss += [m.start(), m.start() + t.index("م") + 1]
                continue
            toks.append(t)
            poss.append(m.start())
        if toks:
            clauses.append((toks, poss))
        if not clauses:
            return _EMPTY

        best_req: Optional[Frame] = None
        offer = 0
        offer_tag = ""
        offer_clause = req_clause = -1
        info = self_act = 0
        study = kin = need = wish = voc = event = resource = material = possess = contact = other = medical = False
        for ci, (tk, ps) in enumerate(clauses):
            after = clauses[ci + 1][0] if ci + 1 < len(clauses) else []
            kin = kin or any(_kin(t) for t in tk)
            r = self._clause_request(tk, ps, after, kin, question, study)
            if r is not None and (best_req is None or r.strength > best_req.strength):
                best_req, req_clause = r, ci
            o, tag = self._clause_offer(tk, kin)
            if o > offer:
                offer, offer_tag, offer_clause = o, tag, ci
            for i, t in enumerate(tk):
                b = _bare(t)
                nx = tk[i + 1] if i + 1 < len(tk) else ""
                if b in NEED_SELF:
                    need = True
                elif b in WISH:
                    wish = True
                elif b in VOCATIVE:
                    voc = True
                if b in FAILED and i and _bare(tk[i - 1]) in NEGATORS and nx in _LIFE_VERBS:
                    self_act = 2                   # «ما قدرت احضر/اسجل»: ليس تعثراً في الدراسة
                if (b in NEED_SELF or b in WISH) and nx in SELF_VERBS:
                    self_act = max(self_act, 1 if nx in SELF_SOFT else 2)
                if t in ("اعرف", "يعرف", "تعرفون", "تعرفين", "يدري") and nx in WH or (
                    i <= 1 and t in ("متي", "موعد")
                ):
                    info = 2
                elif t in ("يعرف", "تعرفون") and _noun(nx) in _LOOKUP:
                    info = max(info, 1)            # «احد يعرف ايميل الدكتوره»
                elif i <= 1 and t in WH:
                    info = max(info, 1)
                bare = _noun(b)
                if bare in EVENT:
                    event = True
                if bare in RESOURCE or b in RESOURCE:
                    resource = True
                if bare in STUDY_NOUN or _is_task(tk, i):
                    study = True
                if bare in _DOCTOR and nx in _MEDICAL:
                    medical = True
                if bare in MATERIAL or b in MATERIAL:
                    material = True
                if b in INDEF and self._is_other_verb(tk[i + 1:i + 3]):
                    other = True
                if _POSSESS_YOU.match(t):
                    possess = True
                if b in CONTACT:
                    contact = True

        # أدلة عرض على مستوى الرسالة: «محتاج مساعده في بحثك؟»، «خلها علينا»
        if offer < 2:
            if _REASSURE.search(text):
                offer, offer_tag, offer_clause = 2, "reassure", -1
            elif possess and (question or contact) and not (best_req and best_req.self_benefit):
                offer, offer_tag, offer_clause = 2, "your_work", -1

        if offer >= 2:
            # الطلب يغلب العرض فقط إن كان في بند آخر ومستفيده المتكلم صراحة
            if not (best_req is not None and best_req.strength >= 2 and best_req.self_benefit
                    and req_clause != offer_clause and offer_clause != -1):
                return Frame(role="offer", strength=offer, tags=[offer_tag], need=need)
        if best_req is not None:
            best_req.role = "request"
            best_req.need = need
            best_req.later_clause = req_clause > 0
            best_req.stuck = best_req.tags[0] in ("failed", "learn")
            best_req.study = study or (best_req.stuck and material)   # «ما فهمنا طريقه الحل»
            if best_req.strength == 1 and best_req.tags[-1] in _PARTIAL_TAGS and any(
                    is_subject(t) for tk, _ in clauses for t in tk):
                best_req.study = True              # «مساعده في الاحياء»
            best_req.study_need = best_req.strength == 1 and best_req.tags[-1] in _PARTIAL_TAGS and not (
                self._advertises(clauses) or self._understood(clauses))
            best_req.serves = best_req.tags[0] in _SERVICE_TAGS
            best_req.seeks_agent = best_req.strength >= 2 and best_req.tags[0] in _AGENT_TAGS
            best_req.survives_negation = (
                best_req.self_benefit or best_req.strength >= 3
                or best_req.tags[0].startswith("need_") or question
            )
            return best_req
        if self_act:
            return Frame(role="self", strength=self_act, tags=["self_action"], need=need)
        if info and not material:
            return Frame(role="info", strength=info, tags=["info_question"], need=need)
        task = None if need or question or info else self._own_task(clauses)
        if task is not None and task.role == "chatter":
            return task                            # «عندي واجب بروح احله» ليس عرضاً ولا طلباً
        if offer:
            return Frame(role="offer", strength=1, tags=[offer_tag], need=need)
        if medical:
            return Frame(role="other", strength=2, tags=["medical"], need=need)
        if other:
            return Frame(role="other", strength=1, tags=["other_errand"], need=need)
        if task is not None:
            return task
        if not need and not question and (
            clauses[0][0][0] == "خلاص" or any(t in THANKS for t in clauses[-1][0])
        ):   # «خلاص احد ساعدني في البحث»، «وحده ساعدتني مشكورين»
            return Frame(role="chatter", strength=1, tags=["settled"], need=False)
        if not need and not question and not kin and any(self._others_work(t) for tk, _ in clauses for t in tk):
            return Frame(role="chatter", strength=1, tags=["others_work"], need=False)
        if (wish or voc) and event and not need and not resource:
            return Frame(role="chatter", strength=1, tags=["wish_or_vocative"], need=False)
        return Frame(need=need) if need else _EMPTY

    # ── احتياج دراسي ناقص الصياغة ─────────────────────────────────────────
    def _own_task(self, clauses: List[Tuple[List[str], List[int]]]) -> Optional[Frame]:
        """«عندي كويز بكره»: مهمة على المتكلم. يعيد الكلمات التي لا يفسرها وقت أو
        موعد أو موضوع («مع قروب»، «ونعسانه») ليحكم عليها المحرك، ويعيد chatter
        إن أُنجزت المهمة أو سيؤديها بنفسه أو طلب الدعاء فقط."""
        pos, left, settled = -1, [], False
        for tk, ps in clauses:
            i, n, topic = 0, len(tk), 0
            while i < n:
                t, b = tk[i], _bare(tk[i])
                nx = _bare(tk[i + 1]) if i + 1 < n else ""
                if b == "عندي" and pos < 0:
                    k = next((k for k in range(i + 1, min(n, i + 4)) if self._task_noun(tk[k])), -1)
                    if k > 0 and all(tk[m] in _TASK_NEUTRAL for m in range(i + 1, k)):
                        pos, i = ps[i], k + 1
                        continue
                done = next((d for d in _DONE if b.startswith(d) and b[len(d):] in ("", "ه", "ها", "هم")), None)
                if b in NEGATORS and any(nx.startswith(d) for d in _DONE):
                    i += 2                          # «ولا سويت شي»، «ما خلصته»: المهمة باقية
                    continue
                # «خلصت المشروع لكن عندي اختبار»: المنجز قبل «عندي» عمل آخر
                if done and pos >= 0 or b in _BY_MYSELF or nx in _BLESSING or self._will_do(b):
                    settled = True
                elif done or b == "عن":
                    topic = 5
                elif topic and b not in NEGATORS and b not in FOUND:
                    topic -= 1
                elif not (t in _TASK_NEUTRAL or b in _TASK_NEUTRAL or t[:1] == "ب" and t[1:] in _TASK_NEUTRAL or t.isdigit() or t == "شي" or self._task_noun(t)):
                    left.append(t)
                i += 1
        if pos < 0:
            return None
        if settled:
            return Frame(role="chatter", strength=2, tags=["settled_task"])
        return Frame(trigger="عندي", pos=pos, end=pos + 4, tags=["own_task"], own_task=tuple(left))

    @staticmethod
    def _task_noun(tok: str) -> bool:
        t = _noun(tok)
        return t in _OWN_TASK or (t.endswith(("ين", "ات")) and t[:-2] in _OWN_TASK)

    def _will_do(self, tok: str) -> bool:
        """«بسويه/بحله/بكتبها»: سيفعله المتكلم بنفسه."""
        return tok[:1] == "ب" and tok.endswith(("ه", "ها")) and any(
            tok[1:1 + n] in self._stems and tok[1 + n:] in ("ه", "ها") for n in self._stem_lens)

    @staticmethod
    def _advertises(clauses: List[Tuple[List[str], List[int]]]) -> bool:
        """«مساعده الطلاب في الواجبات والبحوث»: عنوان خدمة لا حاجة طالب."""
        words = [_noun(_bare(t)) for tk, _ in clauses for t in tk]
        return sum(w in _PLURAL_WORK for w in words) >= 2 or any(w in _AUDIENCE for w in words)

    @staticmethod
    def _understood(clauses: List[Tuple[List[str], List[int]]]) -> bool:
        """«ما فهمت الدرس بعدين فهمته»."""
        return any(t[:4] == "فهمت" and t[4:] in ("ه", "ها") and not (i and _bare(tk[i - 1]) in NEGATORS)
                   for tk, _ in clauses for i, t in enumerate(tk))

    def names_nothing(self, text: str) -> bool:
        """هل الرسالة بلا مطلوب مسمّى («محتاج احد ضروري») أو بمطلوب مبهم («عندي طلب صغير»)؟"""
        words = [_bare(t) for t in _TOKEN_RE.findall(text) if t not in _PUNCT]
        return all(w in _FUNCTION for w in words) or any(_noun(w) in _OPEN_TASKS for w in words)

    @staticmethod
    def wanted(text: str) -> Tuple[str, int, str]:
        """رأس المطلوب وموضعه وما بعده: «ابغى قهوه قبل المحاضره» و«من يعرف مشغل حلو»
        ⇒ «قهوه» و«مشغل». فارغ إن لم تُسمِّ الرسالة مطلوباً بعد حاجة أو «يعرف»."""
        toks = [(m.group(0), m.start()) for m in _TOKEN_RE.finditer(text)]
        bare = [_bare(t) for t, _ in toks]
        for i, b in enumerate(bare):
            if b in NEED_SELF or b in WISH or b in ("تعرفون", "تعرفين") or (
                b in ("يعرف", "تعرف", "عنده") and i and (bare[i - 1] in INDEF or bare[i - 1] == "من")
            ):
                j = i + 1
                while j < len(bare) and (bare[j] in _FILLER or bare[j] in NEED_SELF):   # «ابي اطلب عشاء»
                    j += 1
                if j < len(bare) and bare[j] not in _PUNCT:
                    return bare[j], toks[j][1], bare[j + 1] if j + 1 < len(bare) else ""
                break
        return "", -1, ""

    @staticmethod
    def may_be_study(head: str) -> bool:
        """رأس لا يُحكم عليه بأنه غير دراسي: منفّذ أو شخص أو مادة أو مهمة مبهمة («ابي حل»)."""
        h = _noun(head)
        return not h or head in _FUNCTION or h in _OPEN_HEAD

    # ── الطلب ────────────────────────────────────────────────────────────
    def _benefit(self, tk: List[str], i: int, ben: str) -> str:
        """المستفيد من فعل في الموضع i: لاحقته، أو «لي/لكم» خلال ثلاث كلمات بعده."""
        if ben:
            return ben
        for t in tk[i + 1:i + 5]:
            if t in _SELF_TOK:
                return "S"
            if t in _YOU_TOK:
                return "Y"
            if t in _OTHER_TOK:
                return "O"
        return ""

    def _is_provider(self, tok: str) -> bool:
        """«مدرس/بمدرس/لمدرس» نكرة؛ «المدرس» معروف بعينه فلا يُطلب."""
        return tok in self._providers or (tok[:1] in "بل" and tok[1:] in self._providers)

    @staticmethod
    def _head(bare: List[str], start: int) -> int:
        """أول كلمة بعد الحشو: رأس الاسم المطلوب («قهوه مختصه» رأسها قهوه لا مختصه)."""
        while start < len(bare) and bare[start] in _FILLER:
            start += 1
        return start

    def needs_next(self, before: str) -> bool:
        """هل تنتهي before بكلمة حاجة؟ («… وابي » قبل كلمة ما)"""
        toks = before.split()
        return bool(toks) and _bare(toks[-1]) in NEED_SELF

    def _clause_request(
        self, tk: List[str], ps: List[int], after: List[str], kin: bool, question: bool,
        prior_study: bool,
    ) -> Optional[Frame]:
        n = len(tk)
        bare = [_bare(t) for t in tk]
        best: Optional[Frame] = None

        def put(strength: int, i: int, j: int, tag: str, self_ben: bool = False, stem: str = "") -> None:
            nonlocal best
            if best is None or strength > best.strength:
                best = Frame(strength=strength, trigger=tk[j], pos=ps[i], end=ps[j] + len(tk[j]),
                             self_benefit=self_ben, inherent=stem in INHERENT_STEMS, tags=tag.split("+"),
                             explicit=stem in EXPLICIT_STEMS,
                             names_provider=self._is_provider(bare[j]) and bare[j] not in _ANY_FIELD)

        need_i = next((i for i, t in enumerate(bare) if t in NEED_SELF
                       and not self._need_negated(bare, i + 1)
                       and not (i and (bare[i - 1] in REL or bare[i - 1] in UNIVERSAL
                                       or bare[i - 1] in INDEF or bare[i - 1] == "من"))
                       and not (i > 1 and (bare[i - 2] in UNIVERSAL))), -1)
        kin_i = next((i for i, t in enumerate(bare) if _kin(t)), -1)

        for i, t in enumerate(bare):
            prev = bare[i - 1] if i else ""
            nx = bare[i + 1] if i + 1 < n else ""
            is_rel = t in REL or t == "للي"
            if t in _ASK_WHICH and nx in _BEST and i + 2 < n and self._is_provider(bare[i + 2]):
                put(2, i, i + 2, "seek")               # «شنو احسن مدرس كيميا عندكم؟»
                continue
            # «محد يعرف يحل هالمساله؟»: النفي في السؤال بحث عن أحد
            if t in INDEF or is_rel or (t == "من" and nx) or (t == "محد" and question):
                # «لقيت احد يسوي» حلّ لا طلب؛ «ما لقيت احد» طلب
                if prev in FOUND and not (i > 1 and (bare[i - 2] in NEGATORS or bare[i - 2] in _CONDITION)):
                    continue
                if prev == "مع" or self._need_negated(bare, i):   # «ما ابي احد يسوي بحثي»
                    continue
                # «تبون احد يحل لكم / اي احد يبي / مين يحتاج» ليست حاجة المتكلم
                if prev in NEED_YOU_SG and not kin or prev in NEED_YOU_PL:
                    continue
                if (nx in NEED_THIRD or nx in NEED_YOU_SG) and not (nx == "تعرف"):
                    k = self._service_after(tk, i + 2, 3)
                    if k is not None and k[2] == "S":     # «من يبي يسوي لي البحث»
                        put(2, i, k[0], "agent_service", True, k[1])
                    continue
                window = 2 if t == "من" else 6
                hit = self._service_after(tk, i + 1, window)
                if hit is not None:
                    j, stem, ben = hit
                    if ben == "Y":
                        continue
                    if any(b in SELF_VERBS or b in WH for b in bare[i + 1:j] if b not in ABILITY):
                        continue
                    strong = ben == "S" or need_i >= 0 and need_i < i
                    if not strong and not kin and self._about_others(t, nx, bare[j + 1] if j + 1 < n else ""):
                        continue
                    if stem in INHERENT_STEMS and not prior_study and any(b in WH for b in bare[j + 1:j + 4]) and not any(
                        _noun(b) in STUDY_NOUN for b in bare[j + 1:]
                    ):
                        continue   # «احد يشرح لي وش صار امس»: حكاية لا درس
                    # «المعلمه اللي تشرح غايبه»: الموصول وصف، ولا يصير طلباً إلا
                    # بحاجة قبله أو دعوة للتواصل بعده («اللي يقدر يحل يكلمني»)
                    if is_rel and not strong and not any(b in CONTACT for b in bare[j + 1:] + after):
                        continue
                    put(3 if strong else 2, i, j, "agent_service", ben == "S", stem)
                    continue
                # أي فعل آخر مستفيده المتكلم ومفعوله عمل دراسي: «احد يعيد لي الشرح»،
                # «ابي احد يكمل التقرير» — بلا قائمة أفعال، بالتركيب وحده
                g = self._generic_service(
                    bare, i, need_i >= 0 and need_i < i or (kin and prev in NEED_THIRD),
                    prior_study or any(_is_task(bare, k) for k in range(i)))
                if g is not None and not is_rel:
                    put(3, i, g, "agent_generic", True)
                    continue
                # «احد عنده ملخص الماده؟»، «مين عنده خبره في SPSS؟»
                if not is_rel and nx in ("عنده", "عندو", "عندها", "معه", "معها") and i + 2 < n and (
                    bare[i + 2] in MATERIAL or bare[i + 2] in self._providers or bare[i + 2] == "خبره"
                ):
                    put(2, i, i + 2, "agent_has")
                    continue
                if question and nx[:1] == "ل" and nx[1:] in WORK_ITEM:   # «احد لواجب المحاسبه؟»
                    put(2, i, i + 1, "agent_skilled")
                    continue
                if nx == "يشتغل" and i + 3 < n and bare[i + 2] == "علي":   # «احد يشتغل على spss؟»
                    put(2, i, i + 1, "agent_skilled")
                    continue
                # «احد فاهم/شاطر بالاحصاء»، «مين يفهم في الشبكات»
                for j in range(i + 1, min(n, i + 4)):
                    if bare[j] in SKILLED:
                        put(2, i, j, "agent_skilled")
                        break
                    if bare[j] in self._providers and (
                        j == i + 1 or any(b in ABILITY or b in SEEK for b in bare[i + 1:j])
                    ):
                        put(2, i, j, "agent_provider")
                        break
            elif t in SEEK:
                neg = i and bare[i - 1] in NEGATORS
                j = self._head(bare, i + 1)
                if j < n and (self._is_provider(bare[j]) or (
                    bare[j] in INDEF and not neg and j + 1 < n and t not in ("القي", "الاقي", "احصل")
                )):
                    put(2, i, j, "seek")
            elif t in EXIST and question and nx in self._providers:
                put(2, i, i + 1, "agent_provider")     # «فيه معلمه تجي البيت؟»
            else:
                stem = self._imperative_to_self(t)
                if stem and prev not in INDEF and prev not in REL and prev != "من" and not (nx in INDEF or nx.startswith("ال") and stem == "ساعد"):
                    put(2, i, i, "imperative", True, stem)
                    continue
                v = self._verb(tk[i])
                if v and v[0] == 3 and prev not in FOUND:
                    ben = self._benefit(tk, i, v[2])
                    # «تشرحين لي؟ / ممكن تساعدوني»: مخاطَب + مستفيد هو المتكلم
                    if ben == "S" and t[:1] == "ت" and not prev.startswith("ال") and prev not in REL:
                        # الجمع نداء للمجموعة؛ المفرد غالباً حديث مع شخص بعينه
                        plural = "و" in t[len(v[1]) + 1:]
                        if not plural and kin and need_i < 0 and not question:
                            continue   # «امي معلمه وتساعدني بالواجب»: هي، لا أنتِ
                        put(2 if plural or need_i >= 0 else 1, i, i, "asked_you", True, v[1])

        # حاجة + اسم مقدّم خدمة: «ابي مدرس فيزياء»، «اختي تحتاج معلمه»، «ابي خصوصي»
        anchor = need_i
        if anchor < 0 and kin_i >= 0:
            anchor = next((k for k in range(kin_i + 1, min(n, kin_i + 6)) if bare[k] in NEED_THIRD), -1)
            if anchor >= 0 and "ضعيف" in bare[anchor]:
                put(1, kin_i, anchor, "kin_struggles")
        if anchor >= 0:
            for j in range(anchor + 1, min(n, anchor + 5)):
                b = bare[j][1:] if bare[j][:1] == "ب" else bare[j]
                if bare[j] in self._providers or b in self._providers:
                    put(2, anchor, j, "need_provider")
                    break
                if bare[j] == "حل" and bare[j - 1] in _OTHER_TOK and (
                    prior_study or any(_is_task(bare, k) for k in range(anchor))
                ):
                    put(2, anchor, j, "need_solution", False, "حل")    # «عندي واجب وابي له حل»
                    break
                if bare[j] in HELP_NOUN or b in HELP_NOUN:
                    put(1, anchor, j, "need_help")
                    break
                if j == anchor + 1 and (
                    bare[j] in DELIVERABLE or (bare[j] == "عرض" and j + 1 < n and bare[j + 1] == "عن")
                ):
                    put(2, anchor, j, "need_work")
                    break
                if bare[j] in MATERIAL and j + 1 < n and _noun(bare[j + 1]) in STUDY_UNIT:
                    put(2, anchor, j + 1, "need_material", False, "حل")
                    break
        elif any(b in WISH for b in bare[:2]) and any(b.lstrip("ب") in self._providers for b in bare[1:4]):
            j = next(k for k in range(1, 4) if bare[k].lstrip("ب") in self._providers)
            put(2, 0, j, "need_provider")

        if best is not None and best.strength >= 2:
            if best.self_benefit and any(
                b in _COMPREHEND and i and bare[i - 1] in NEGATORS for i, b in enumerate(bare)
            ):
                best.explicit = True   # «ما فهمت الفرق بينهم احد يوضح لي»: ما لم يُفهم هو الموضوع
            return best

        for i, t in enumerate(bare):
            nx = bare[i + 1] if i + 1 < n else ""
            if t in NEGATORS and nx in FAILED:
                obj = bare[i + 2] if i + 2 < n else ""
                if obj in _LIFE_VERBS:
                    continue
                if obj not in _WHEN_WHERE:                          # «ما عرفنا متى الاختبار»: معلومة
                    put(1, i, i + 1, "failed+grasp" if self._grasp(tk, bare, i + 1) else "failed")
            elif t in NEGATORS and i + 2 < n and (
                nx in FOUND and _noun(bare[i + 2]) in MATERIAL                   # «ما لقيت حل»
                or nx == "ادري" and i + 3 < n and bare[i + 2] in _HOW and (      # «مدري كيف ابدا»
                    bare[i + 3] == "ابدا" or (self._verb(tk[i + 3]) or (0,))[0] == 1)
            ):
                # «ما لقيت حل» وحدها لا تسمّي موضوعاً؛ «ما لقيت حل للواجب» تسمّيه
                named = nx not in FOUND or any(_noun(b) in STUDY_NOUN for b in bare[i + 3:])
                put(1, i, i + 2, "failed+grasp" if named else "failed")
            elif t in NEGATORS and nx == "عندي" and i + 2 < n and bare[i + 2] in _LACK:
                put(1, i, i + 2, "failed+grasp")       # «ما عندي وقت اسوي العرض»
            elif t in STRUGGLE and nx and not (i and (bare[i - 1] in REL or bare[i - 1] in UNIVERSAL)):
                put(1, i, i, "failed+grasp")
            elif t in LEARN:
                # «ما ادري كيف احل»: النافي جزء من العجز نفسه
                v = self._verb(tk[i + 1]) if nx else None
                if v and v[0] == 1:
                    # «احد يعرف كيف احل المصفوفات؟» يخاطب من يعينه؛ «كيف احل» وحدها تساؤل
                    asked = i > 1 and bare[i - 1] in ABILITY and bare[i - 2] in INDEF
                    put(2 if asked else 1, i, i + 1, "learn", False, v[1])
            elif (t == "كم" and nx in PRICE_ASK) or t == "بكم":
                # «كم سعر حل واجب؟» مشترٍ يسأل عن الخدمة نفسها
                service = any(
                    _noun(b) in WORK_ITEM or _noun(b) in ("حصه", "حصص", "درس", "دروس") for b in bare[i + 1:i + 6]) or any(
                    self._is_provider(b) for b in bare[i + 1:i + 6])
                put(2 if service else 1, i, i + (1 if t == "كم" else 0), "price_ask")
        # «ممكن حل الواجب»، «لو سمحتوا ملخص الماده»
        if any(b in POLITE for b in bare[:2]) or bare[-1] in _PLEASE:
            for j in range(0 if bare[-1] in _PLEASE else 1, min(n - 1, 4)):
                if bare[j] in MATERIAL and _noun(bare[j + 1]) in STUDY_UNIT:
                    put(2, 0, j + 1, "polite_material", False, "حل")
                    break
        # شظايا اسمية بلا فعل: «مدرس فيزياء ضروري»، «مساعده في الاحصاء»
        if best is None and n <= 6:
            if bare[0] in RESOURCE and (question or any(b in URGENT or b in INDEF for b in bare[1:])):
                # «تلخيص الفصل الاول ضروري»: الاستعجال في آخر الشظية حاجةٌ لا خبر
                put(2 if n > 2 and bare[-1] in URGENT else 1, 0, 0, "fragment")
            if bare[0] in HELP_NOUN and n >= 2 and (
                bare[1] == "في" or tk[1][:1] == "ب" or any(_noun(b) in STUDY_NOUN for b in bare[1:4])
            ):
                put(1, 0, 0, "fragment")
            elif bare[0] in self._providers and (
                any(b in URGENT or b in POLITE for b in bare) or (question and n <= 3)
            ):
                put(2, 0, 0, "fragment")
        return best

    def _grasp(self, tk: List[str], bare: List[str], j: int) -> bool:
        """هل العجز عن الفهم أو عن أداء العمل نفسه؟ «ما فهمت الدرس»، «ما قدرت احل»."""
        obj = bare[j + 1] if j + 1 < len(bare) else ""
        if bare[j] in _COMPREHEND:
            return obj not in WH
        v = self._verb(tk[j + 1]) if obj else None
        return bool(v and v[0] == 1) or obj in ("استوعب", "افهم") or (
            bare[j] in _SETTLE and any(_noun(b) in STUDY_NOUN or b in MATERIAL for b in bare[j + 1:j + 4]))

    @staticmethod
    def _generic_service(bare: List[str], i: int, needed: bool, prior_study: bool) -> Optional[int]:
        """موضع فعل مضارع غائب بعد المنفّذ i، إن خدم المتكلم في اسم دراسي قريب، أو
        عاد ضميره على عمل ذُكر قبله («باقي علي التقرير، احد يكمله عني؟»)."""
        for j in range(i + 1, min(len(bare), i + 4)):
            v = bare[j]
            if v in ABILITY:
                continue
            if len(v) < 4 or v[0] != "ي" or v in _KNOWN or v.startswith(_ERRANDS):
                return None
            tail = bare[j + 1:j + 6]
            own = any(_my_work(t) for t in tail[:3])
            mine = needed or own or v.endswith(("لي", "لنا")) or any(t in _SELF_TOK for t in tail[:3])
            obj = any(_noun(t) in WORK_ITEM or _noun(t) in STUDY_UNIT or _noun(t) in MATERIAL for t in tail) or (
                own or prior_study and (v.endswith(("ه", "ها", "هم")) or tail[:1] and tail[0] in _ON_IT))
            return j if mine and obj else None
        return None

    def _about_others(self, agent: str, nx: str, obj: str) -> bool:
        """«احد زملائي يشرح / احد الطلاب يحل»: واحد من معلومين لا منفّذ مطلوب؛
        «يسوي مشروعها/واجباتهم»: العمل لغائب، فالكلام حكاية لا حاجة."""
        if agent == "احد" and (nx.startswith("ال") or (
            nx.endswith("ي") and nx[0] not in "يت" and nx not in ABILITY and nx not in SKILLED and self._verb(nx) is None
        )):
            return True
        return self._others_work(obj)

    @staticmethod
    def _others_work(tok: str) -> bool:
        return tok.endswith(("ها", "هم")) and tok[:-2] in WORK_ITEM

    @staticmethod
    def _need_negated(bare: List[str], i: int) -> bool:
        """هل الحاجة التي تحكم الموضع i منفية؟ «ما عاد احتاج احد» نعم، «ما فهمت ابي احد» لا."""
        for k in range(i - 1, max(-1, i - 4), -1):
            if bare[k] in NEED_SELF:
                before = bare[k - 1] if k else ""
                return before in NEGATORS or (before == "عاد" and k > 1 and bare[k - 2] in NEGATORS)
        return False

    def _service_after(self, tk: List[str], start: int, window: int) -> Optional[Tuple[int, str, str]]:
        """أول فعل خدمة لغير المتكلم خلال window كلمة: (الموضع، الجذع، المستفيد)."""
        for j in range(start, min(len(tk), start + window)):
            v = self._verb(tk[j])
            if v is None or (v[1] == "حل" and j + 1 < len(tk) and tk[j + 1].startswith("محل")):
                continue   # «تحل محلها» تعبير لا خدمة
            if v[0] == 1:
                return None
            return j, v[1], self._benefit(tk, j, v[2])
        return None

    # ── العرض ────────────────────────────────────────────────────────────
    def _clause_offer(self, tk: List[str], kin: bool) -> Tuple[int, str]:
        n = len(tk)
        bare = [_bare(t) for t in tk]
        best, tag = 0, ""
        for i, t in enumerate(bare):
            prev = bare[i - 1] if i else ""
            nx = bare[i + 1] if i + 1 < n else ""
            # 1) فعل المتكلم: «احل لك»، «نسويه له»، «اسوي بحوث»
            v = self._verb(tk[i])
            if v and v[0] == 1:
                ben = v[2]
                if not ben and nx in _YOU_TOK:
                    ben = "Y"
                elif not ben and nx in _OTHER_TOK:
                    ben = "O"
                if ben == "Y" or (ben == "O" and prev not in GOVERNORS):
                    return 2, "serves_you"
                governed = prev in GOVERNORS or (i > 1 and bare[i - 2] in GOVERNORS and prev in GOVERNORS | INDEF)
                if not governed and ben != "S" and v[1] not in _OWN_STUDY_STEMS and best < 1:
                    best, tag = 1, "speaker_does"
                    # «اسوي بحوث وتقارير» / «احل كويزات»: مفعول نكرة جمع ⇒ خدمة معروضة
                    if nx.endswith("ات") and not nx.startswith("ال") or nx in ("بحوث", "تقارير", "مشاريع", "عروض"):
                        best, tag = 2, "speaker_sells"
            # «محتاج احد يحل عنك؟»: المنفّذ غير معيّن لكن المستفيد هو القارئ
            if t in INDEF and prev not in NEGATORS:
                k = self._service_after(tk, i + 1, 4)
                if k is not None and k[2] == "Y":
                    return 2, "serves_you"
            # 2) حاجة المخاطَب: «تبون احد يحل لكم»، «تحتاج مساعده في واجبك؟»
            if t in NEED_YOU_PL and prev not in NEGATORS:
                return 2, "your_need"
            if t in NEED_YOU_SG and prev not in NEGATORS and not kin and not any(
                b in INDEF or b.startswith("ال") for b in bare[max(0, i - 3):i]
            ):
                return 2, "your_need"
            # 3) حاجة جمهور: «اللي يبي»، «مين يحتاج»، «اي طالب محتاج»
            if (t in NEED_THIRD or t in _THIRD_WISH) and i:
                two = bare[max(0, i - 2):i]
                open_group = (prev in REL or prev in INDEF or prev == "من" or prev in UNIVERSAL
                              or two[0] in UNIVERSAL)
                if t in _THIRD_WISH:
                    open_group = prev in REL
                if open_group and not any(b in NEED_SELF or _kin(b) for b in bare[max(0, i - 3):i]):
                    k = self._service_after(tk, i + 1, 3)
                    if not (k is not None and k[2] == "S"):
                        return 2, "their_need"
            if t in STRUGGLE and (prev in REL or prev in UNIVERSAL):   # «اللي مزنوق بمشروع يراسلني»
                return 2, "their_need"
            # 4) «من عنده واجب يراسلني»، «اي طالب عنده بحث»
            if t in ("عنده", "عندها", "عندهم") and i and _noun(nx) in WORK_ITEM:
                if (prev in REL or prev == "من" or prev in INDEF or prev in UNIVERSAL) and any(
                    b in CONTACT or b in NEED_THIRD for b in bare[i + 2:]
                ):
                    return 2, "their_need"
            if i <= 1 and prev not in NEED_SELF and prev not in NEGATORS:
                served = bare[i + 1:i + 5]
                if t in _PROVIDES and any(self._is_provider(b) or b in INDEF or b == "خدمات" for b in served):
                    return 2, "provides"
                # «اعرف شخص يحل واجبات ممتاز»: يدلّ على منفّذ ولا يبحث عنه
                if t == "اعرف" and (nx in INDEF or nx in self._providers):
                    return 2, "referral"
            # 5) إحالة: «انصحكم بمدرس»، «هذا رقمه»
            if t in REFERRAL and (t[:4] in ("انصح",) or prev in ("هذا", "يبي", "هذي")):
                return 2, "referral"
            # 6) «انا موجود / احنا جاهزين»
            if t in READY and prev in _SPEAKER and best < 1:
                best, tag = 1, "ready"
            if t in _WELCOME and nx != "الله" and (n <= 2 or any(b in CONTACT for b in bare)) and best < 2:
                best, tag = 2, "welcome"
        return best, tag


__all__ = ["Frame", "RequestFrameAnalyzer"]
