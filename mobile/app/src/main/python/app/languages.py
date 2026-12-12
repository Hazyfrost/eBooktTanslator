"""Language profiles for the multi-language translation pipelines.

Contract v1 §1.1: twelve first-class built-in languages (4 Chinese variants +
8 foreign) are bidirectional source *and* target languages, plus arbitrary
valid custom BCP-47 tags. Everything that used to be hard-coded for English
(prompt wording, negation checks, number formats, term morphology, stopwords,
offline demo terms) comes from a profile, so adding a language later is a data
change rather than a rewrite of rules/glossary/termbook/qa.

Backward compatibility: every public function keeps its 1-argument form, with
``target_lang="zh-Hans"`` as the default target.
"""
from __future__ import annotations

import re
from typing import Any

# ---------------------------------------------------------------------------
# Contract v1 §1.1 — language registries
# ---------------------------------------------------------------------------

BUILTIN_LANGUAGES: tuple[str, ...] = (
    "zh-Hans", "zh-Hant", "zh-TW", "zh-HK",
    "en", "ja", "ko", "fr", "de", "es", "it", "ru",
)

CHINESE_VARIANTS: tuple[str, ...] = ("zh-Hans", "zh-Hant", "zh-TW", "zh-HK")

# Legacy source-only set (pre-Contract-v1 projects / TM records).
LEGACY_SOURCE_SUPPORTED: tuple[str, ...] = ("en", "fr", "de", "ru", "ja", "it", "es")

SUPPORTED: tuple[str, ...] = BUILTIN_LANGUAGES

DEFAULT_TARGET: str = "zh-Hans"
DEFAULT_UI_LANGUAGE: str = "zh-Hans"

#: Canonical alias table (keys are lower-case, ``_`` and ``-`` both accepted).
_LANG_ALIASES: dict[str, str] = {
    "zh": "zh-Hans", "zh-cn": "zh-Hans", "zh_cn": "zh-Hans",
    "zh-sg": "zh-Hans", "zh_sg": "zh-Hans",
    "zh-hans": "zh-Hans", "zh_hans": "zh-Hans", "zh-hans-cn": "zh-Hans",
    "zh-hant": "zh-Hant", "zh_hant": "zh-Hant", "zh-hant-tw": "zh-Hant",
    "zh-tw": "zh-TW", "zh_tw": "zh-TW", "zh-tw-hant": "zh-TW",
    "zh-hk": "zh-HK", "zh_hk": "zh-HK", "zh-mo": "zh-HK", "zh_mo": "zh-HK",
    "zh-hant-hk": "zh-HK",
    "en": "en", "en-us": "en", "en_us": "en", "en-gb": "en", "en_gb": "en",
    "ja": "ja", "ja-jp": "ja", "ja_jp": "ja",
    "ko": "ko", "ko-kr": "ko", "ko_kr": "ko",
    "fr": "fr", "fr-fr": "fr", "fr_fr": "fr",
    "de": "de", "de-de": "de", "de_de": "de",
    "es": "es", "es-es": "es", "es_es": "es",
    "it": "it", "it-it": "it", "it_it": "it",
    "ru": "ru", "ru-ru": "ru", "ru_ru": "ru",
}

_BCP47_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")

#: Script class inference for custom BCP-47 tags (base subtag -> script_class).
_CUSTOM_SCRIPT_CLASS: dict[str, str] = {
    "ar": "arabic", "he": "arabic", "fa": "arabic", "ur": "arabic",
    "ps": "arabic", "yi": "arabic", "dv": "arabic", "ug": "arabic",
    "sd": "arabic", "ku": "arabic", "ckb": "arabic",
    "ru": "cyrillic", "uk": "cyrillic", "bg": "cyrillic", "sr": "cyrillic",
    "be": "cyrillic", "kk": "cyrillic", "mk": "cyrillic", "ky": "cyrillic",
    "zh": "han", "ja": "ja", "ko": "ko",
    "el": "greek", "hi": "devanagari", "mr": "devanagari", "ne": "devanagari",
    "th": "thai", "ka": "georgian", "hy": "armenian", "am": "ethiopic",
    "bn": "bengali", "ta": "tamil", "te": "telugu", "gu": "gujarati",
    "pa": "gurmukhi", "ml": "malayalam", "kn": "kannada", "si": "sinhala",
    "lo": "lao", "km": "khmer", "my": "myanmar",
}

#: Right-to-left base subtags.
_RTL_BASES: frozenset[str] = frozenset(
    {"ar", "he", "fa", "ur", "ps", "yi", "dv", "ug", "sd", "ku", "ckb", "arc", "nqo"}
)

#: Script probes used by ``detect_script_match``.
_SCRIPT_PROBES: dict[str, re.Pattern[str]] = {
    "han": re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"),
    "ja": re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]"),
    "ko": re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]"),
    "latin": re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]"),
    "cyrillic": re.compile(r"[\u0400-\u04ff\u0500-\u052f]"),
    "arabic": re.compile(r"[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]"),
    "greek": re.compile(r"[\u0370-\u03ff\u1f00-\u1fff]"),
    "devanagari": re.compile(r"[\u0900-\u097f]"),
    "thai": re.compile(r"[\u0e00-\u0e7f]"),
    "hebrew": re.compile(r"[\u0590-\u05ff]"),
    "armenian": re.compile(r"[\u0530-\u058f]"),
    "georgian": re.compile(r"[\u10a0-\u10ff]"),
    "ethiopic": re.compile(r"[\u1200-\u137f]"),
    "bengali": re.compile(r"[\u0980-\u09ff]"),
    "tamil": re.compile(r"[\u0b80-\u0bff]"),
    "telugu": re.compile(r"[\u0c00-\u0c7f]"),
    "gujarati": re.compile(r"[\u0a80-\u0aff]"),
    "gurmukhi": re.compile(r"[\u0a00-\u0a7f]"),
    "malayalam": re.compile(r"[\u0d00-\u0d7f]"),
    "kannada": re.compile(r"[\u0c80-\u0cff]"),
    "sinhala": re.compile(r"[\u0d80-\u0dff]"),
    "lao": re.compile(r"[\u0e80-\u0eff]"),
    "khmer": re.compile(r"[\u1780-\u17ff]"),
    "myanmar": re.compile(r"[\u1000-\u109f]"),
}

#: Han / Kana / Hangul probes used by ``detect``.
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")

EN_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "have", "has", "had",
    "are", "was", "were", "which", "what", "when", "where", "there", "their",
    "they", "them", "then", "than", "into", "upon", "also", "such", "only",
    "more", "most", "some", "any", "each", "both", "same", "other", "these",
    "those", "been", "being", "will", "would", "could", "should", "shall",
    "may", "might", "must", "not", "but", "its", "his", "her", "our", "your",
    "one", "two", "three", "first", "second", "chapter", "book", "page",
    "see", "cf", "ibid", "note", "notes", "footnote", "however", "therefore",
    "thus", "because", "since", "while", "although", "though", "here", "very",
    "much", "many", "own", "can", "does", "did", "done", "make", "made",
    "like", "just", "even", "over", "under", "between", "within", "about",
})

FR_STOPWORDS = frozenset({
    "le", "la", "les", "un", "une", "des", "du", "de", "d", "l", "et", "ou",
    "mais", "donc", "or", "ni", "car", "que", "qui", "quoi", "dont", "où",
    "dans", "sur", "sous", "avec", "sans", "pour", "par", "entre", "vers",
    "est", "sont", "était", "étaient", "être", "avoir", "a", "ont", "avait",
    "il", "elle", "ils", "elles", "on", "nous", "vous", "ce", "cet", "cette",
    "ces", "son", "sa", "ses", "leur", "leurs", "ne", "pas", "plus", "moins",
    "très", "bien", "aussi", "ainsi", "donc", "toutefois", "chapitre", "page",
    "voir", "cf", "ibid", "note", "notes", "comme", "si", "quand", "alors",
})

DE_STOPWORDS = frozenset({
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einem",
    "einer", "eines", "und", "oder", "aber", "denn", "doch", "nicht", "kein",
    "keine", "mit", "ohne", "für", "von", "vom", "zu", "zum", "zur", "auf",
    "unter", "über", "zwischen", "innerhalb", "ist", "sind", "war", "waren",
    "sein", "haben", "hat", "hatte", "werden", "wird", "wurde", "es", "er",
    "sie", "wir", "ihr", "dies", "diese", "dieser", "jene", "auch", "noch",
    "nur", "mehr", "sehr", "so", "wie", "wenn", "dass", "daß", "weil", "obwohl",
    "kapitel", "seite", "siehe", "vgl", "ebd", "anmerkung", "anmerkungen",
})

RU_STOPWORDS = frozenset({"и","в","во","не","что","он","на","я","с","со","как","а","то","все","она","так","его","но","да","ты","к","у","же","вы","за","бы","по","только","ее","мне","было","вот","от","меня","еще","нет","о","из","ему","теперь","когда","даже","ну","вдруг","ли","если","уже","или","ни","быть","был","него","до","вас","ведь","там","потом","себя","ничего","ей","может","они","тут","где","есть","надо","ней","для","мы","тебя","их","чем","была","сам","чтоб","без","будто","чего","раз","тоже","себе","под","будет","тогда","кто","этот","того","потому","этого","какой","совсем","ним","здесь","этом","один","почти","мой","тем","чтобы","нее","сейчас","были","куда","зачем","всех","никогда","можно","при","наконец","два","об","другой","хоть","после","над","больше","тот","через","эти","нас","про","всего","них","какая","много","разве","три","эту","моя","впрочем","хорошо","свою","этой","перед","иногда","лучше","чуть","том","нельзя","такой","им","более","всегда","конечно","всю","между","глава","страница"})
JA_STOPWORDS = frozenset({"の","に","は","を","が","で","と","も","から","まで","より","へ","や","か","ね","よ","です","ます","である","だ","た","て","し","れ","さ","な","この","その","あの","これ","それ","あれ","ここ","そこ","どこ","そして","しかし","また","ため","もの","こと","よう","など","だけ","ほど","ので","のに","でも"})
IT_STOPWORDS = frozenset({"il","lo","la","i","gli","le","un","uno","una","di","del","dello","della","dei","degli","delle","a","al","allo","alla","ai","agli","alle","da","dal","dallo","dalla","dai","dagli","dalle","in","nel","nello","nella","nei","negli","nelle","con","su","sul","sullo","sulla","sui","sugli","sulle","per","tra","fra","e","ed","o","od","ma","però","che","chi","cui","non","né","neppure","nemmeno","senza","è","sono","era","erano","essere","avere","ha","hanno","aveva","questo","questa","questi","queste","quello","quella","quelli","quelle","suo","sua","loro","come","quando","dove","anche","più","meno","molto","poco","capitolo","pagina","nota","note","vedi","cfr"})
ES_STOPWORDS = frozenset({"el","la","los","las","un","una","unos","unas","de","del","al","a","en","con","por","para","sin","sobre","entre","hacia","y","e","o","u","pero","sino","que","quien","cual","cuyo","no","ni","nunca","jamás","nadie","nada","tampoco","es","son","era","eran","ser","estar","está","están","ha","han","había","este","esta","estos","estas","ese","esa","esos","esas","aquel","aquella","su","sus","como","cuando","donde","también","más","menos","muy","poco","mucho","capítulo","página","nota","notas","véase","cfr"})

ZH_STOPWORDS = frozenset({
    "的", "了", "是", "在", "和", "与", "及", "或", "而", "也", "就", "都", "又",
    "这", "那", "这个", "那个", "这些", "那些", "一个", "一种", "我们", "你们",
    "他们", "它们", "自己", "因为", "所以", "但是", "然而", "因此", "如果",
    "虽然", "并且", "以及", "对于", "关于", "由于", "可以", "没有", "不是",
    "已经", "还是", "只是", "这样", "那样", "什么", "怎么", "为什么", "其",
    "之", "者", "所", "被", "把", "从", "向", "对", "为", "以", "于", "则",
    "即", "亦", "乃", "矣", "焉", "哉", "乎", "者", "曰", "第一章", "第二章",
    "第三章", "页", "注", "注释", "参见", "同上", "见", "第", "章", "节",
})

KO_STOPWORDS = frozenset({
    "이", "그", "저", "것", "수", "등", "및", "또는", "그리고", "그러나",
    "하지만", "그래서", "따라서", "왜냐하면", "만약", "비록", "때문에",
    "있다", "없다", "하다", "되다", "이다", "아니다", "그것", "이것", "저것",
    "여기", "거기", "저기", "우리", "너희", "그들", "자기", "에서", "에게",
    "으로", "로써", "보다", "부터", "까지", "처럼", "만큼", "대해", "관해",
    "위해", "통해", "제1장", "제2장", "페이지", "주", "주석", "참조", "같은",
})

EN_DEMO = {
    "value-form": "价值形式", "use-value": "使用价值", "exchange": "交换",
    "commodity": "商品", "capital": "资本", "substance of value": "价值实体",
    "form of appearance": "表现形式", "marx": "马克思", "grundrisse": "《政治经济学批判大纲》",
    "social relation": "社会关系", "method": "方法",
}
FR_DEMO = {
    "valeur": "价值", "forme-valeur": "价值形式", "valeur d'usage": "使用价值",
    "valeur d'échange": "交换价值", "marchandise": "商品", "capital": "资本",
    "rapport social": "社会关系", "travail abstrait": "抽象劳动",
    "plus-value": "剩余价值", "marx": "马克思", "procès de production": "生产过程",
}
DE_DEMO = {
    "wert": "价值", "wertform": "价值形式", "gebrauchswert": "使用价值",
    "tauschwert": "交换价值", "ware": "商品", "kapital": "资本",
    "gesellschaftliches verhältnis": "社会关系", "abstrakte arbeit": "抽象劳动",
    "mehrwert": "剩余价值", "marx": "马克思", "produktionsprozess": "生产过程",
}

RU_DEMO = {"стоимость":"价值","форма стоимости":"价值形式","потребительная стоимость":"使用价值","меновая стоимость":"交换价值","товар":"商品","капитал":"资本","общественное отношение":"社会关系","абстрактный труд":"抽象劳动","прибавочная стоимость":"剩余价值","маркс":"马克思","процесс производства":"生产过程"}
JA_DEMO = {"価値":"价值","価値形態":"价值形式","使用価値":"使用价值","交換価値":"交换价值","商品":"商品","資本":"资本","社会関係":"社会关系","抽象労働":"抽象劳动","剰余価値":"剩余价值","マルクス":"马克思","生産過程":"生产过程"}
IT_DEMO = {"valore":"价值","forma di valore":"价值形式","valore d'uso":"使用价值","valore di scambio":"交换价值","merce":"商品","capitale":"资本","rapporto sociale":"社会关系","lavoro astratto":"抽象劳动","plusvalore":"剩余价值","marx":"马克思","processo di produzione":"生产过程"}
ES_DEMO = {"valor":"价值","forma de valor":"价值形式","valor de uso":"使用价值","valor de cambio":"交换价值","mercancía":"商品","capital":"资本","relación social":"社会关系","trabajo abstracto":"抽象劳动","plusvalía":"剩余价值","marx":"马克思","proceso de producción":"生产过程"}

# Chinese variants are already Chinese: the demo termbook maps the source form
# onto the Simplified target form (identity for zh-Hans, OpenCC-normalised for
# the traditional variants).
ZH_HANS_DEMO = {
    "价值形式": "价值形式", "使用价值": "使用价值", "交换价值": "交换价值",
    "商品": "商品", "资本": "资本", "价值实体": "价值实体", "表现形式": "表现形式",
    "马克思": "马克思", "政治经济学批判大纲": "政治经济学批判大纲",
    "社会关系": "社会关系", "生产过程": "生产过程", "抽象劳动": "抽象劳动",
    "剩余价值": "剩余价值",
}
ZH_HANT_DEMO = {
    "價值形式": "价值形式", "使用價值": "使用价值", "交換價值": "交换价值",
    "商品": "商品", "資本": "资本", "價值實體": "价值实体", "表現形式": "表现形式",
    "馬克思": "马克思", "政治經濟學批判大綱": "政治经济学批判大纲",
    "社會關係": "社会关系", "生產過程": "生产过程", "抽象勞動": "抽象劳动",
    "剩餘價值": "剩余价值",
}
KO_DEMO = {
    "가치": "价值", "가치형태": "价值形式", "사용가치": "使用价值",
    "교환가치": "交换价值", "상품": "商品", "자본": "资本",
    "사회관계": "社会关系", "추상노동": "抽象劳动", "잉여가치": "剩余价值",
    "마르크스": "马克思", "생산과정": "生产过程",
}

EN_INSTRUCTIONS = (
    "英语源文：注意否定范围（not / never / unless）、条件句与比较级；"
    "复合名词与同位语按原结构直译，不合并为概括性表述。"
)
FR_INSTRUCTIONS = (
    "法语源文：ne … pas / ne … jamais / aucun / sans / ni 的否定范围必须完整保留，"
    "不得把双重否定或限定否定译成肯定；dont / que / qui / où 关系代词与 y / en 的指代对象要照原文落实，不得省略；"
    "passé composé、imparfait、plus-que-parfait 与 subjonctif 的时态、语气差别不得抹平为一般陈述；"
    "性数配合只影响法语表达，不得据此增删原文的命题；« » 引号与法文省音形式（l'、d'）按原文保留形式后再译内容；"
    "法语的千位空格与小数逗号属于数字格式，不是内容，可照数值等价转换但不得改变数值；"
    "l'、d'、qu'、jusqu' 等省音与连诵按原词还原后再译，不得把省音后的残形当独立词；"
    "法语的主语倒装、强调结构（c'est … qui/que）与副词位置不得改变原句的信息焦点。"
)
DE_INSTRUCTIONS = (
    "德语源文：注意框型结构（Satzklammer）与可分动词，谓语的两部分必须一起译出，不得漏掉前缀；"
    "复合名词按构词成分直译并保持全书一致，不得拆成解释性句子；"
    "Konjunktiv I / II 表示的间接引语、非现实条件与推测语气必须保留，不得改成直陈事实；"
    "名词首字母大写、ß 与 ä/ö/ü 是原词的一部分，括注原词时须原样保留；"
    "被动、情态动词（müssen / können / sollen / dürfen）与 nicht / kein / nie / ohne / weder … noch 的否定范围不得弱化；"
    "德语逗号小数点和句点千位分隔属于数字格式，可等价转换但不得改变数值；"
    "weil / obwohl / dass / wenn 等从句的动词末位结构与 zu 不定式必须还原为中文的因果、让步、条件分句；"
    "doch / ja / halt / eben 等情态小品词的信息焦点不得删除，也不得加码成原文没有的断言。"
)

RU_INSTRUCTIONS = ("俄语源文：格（падеж）与前置词（в / на / с / по / из / от / к / у）共同决定的句法关系必须译出，不得只看词序；完成体／未完成体的完成、反复、持续含义不得抹平；形动词、副动词短语要还原为中文分句或定语，不得漏译动作主体；否定（не / нет / никогда / никто / ничто / без / нельзя / ни … ни）的范围必须完整保留；俄语破折号、引号« »与书名号按原文结构处理。")
JA_INSTRUCTIONS = ("日语源文：は／が／を／に／で／と 等助词标示的格关系必须落实，主题与主语不得混为一谈；「である／だ／です／ます」的文体层次在译文中保持学术书面语，不随意口语化；被动态、使役态、授受表达（てあげる／てもらう／てくれる）的方向性必须译出，不得反转；「ない／ぬ／ません／ではない／ず／なし」等否定的范围要完整；日语汉字词不得直接照搬成中文（如「検討」「対応」需按语境译），假名部分不得残留；片假名外来语按通行译法或括注原文。")
IT_INSTRUCTIONS = ("意大利语源文：冠词与前置词的缩合（del / della / nel / sul / al / dal）标示的限定与方位关系必须译出；虚拟式（congiuntivo）、条件式与直陈式的语气差别不得抹平，passato remoto 与 passato prossimo 的叙事层次要区分；代词式动词与附着代词（ne / ci / lo / la / gli / le）的指代对象必须落实，不得省略；否定（non / né / neppure / nemmeno / senza / nulla / nessuno）的范围完整保留；重音符号与省音形式属于原词，括注时原样保留。")
ES_INSTRUCTIONS = ("西班牙语源文：ser／estar 的区别、虚拟式（subjuntivo）与陈述式的语气差别必须保留；过去时（pretérito / imperfecto / pluscuamperfecto）的体貌与叙事层次不得抹平；附着代词（lo / la / los / las / le / les / se）与反身／被动 se 的指代对象必须落实；否定（no / nunca / jamás / nadie / nada / ni / sin / tampoco）的范围完整保留；ñ、重音符号与倒问号（¿ / ¡）是原文形式，括注原词时原样保留。")

ZH_HANS_INSTRUCTIONS = (
    "简体中文源文：文言与白话的层次要区分，不得把文言虚词（之／其／者／所／乃／矣）当作无义词删除；"
    "四字格、成语与典故按原义直译，不得拆解成解释性长句，也不得替换为近义成语；"
    "「的／地／得」「了／着／过」标示的体貌与结构关系必须译出；"
    "「不／没／无／未／非／别／莫／勿」的否定范围完整保留，双重否定不得改成肯定；"
    "书名号《》、引号「」“”与顿号、分号属于原文标点结构，按目标语言规范转换但不得改变层级；"
    "中文数字（一、二、十、百、千、万、亿）与阿拉伯数字混用时按数值等价转换，不得改变数值。"
)
ZH_HANT_INSTRUCTIONS = (
    "繁體中文源文：文言與白話的層次要區分，不得把文言虛詞（之／其／者／所／乃／矣）當作無義詞刪除；"
    "四字格、成語與典故按原義直譯，不得拆解成解釋性長句，也不得替換為近義成語；"
    "「的／地／得」「了／著／過」標示的體貌與結構關係必須譯出；"
    "「不／沒／無／未／非／別／莫／勿」的否定範圍完整保留，雙重否定不得改成肯定；"
    "書名號《》、引號「」『』與頓號、分號屬於原文標點結構，按目標語言規範轉換但不得改變層級；"
    "繁體字形（如「裡／裏」「為／爲」「著／着」）的異體差異不影響語義，但括註原詞時須原樣保留。"
)
ZH_TW_INSTRUCTIONS = (
    "臺灣正體中文源文：字形與用詞均為臺灣規範（如「記憶體」「軟體」「網路」「計程車」），"
    "不得按大陸用語習慣改寫原意；文言虛詞（之／其／者／所／乃／矣）不得當作無義詞刪除；"
    "四字格、成語與典故按原義直譯，不得拆解成解釋性長句；"
    "「的／地／得」「了／著／過」標示的體貌與結構關係必須譯出；"
    "「不／沒／無／未／非／別／莫／勿」的否定範圍完整保留；"
    "臺式標點（「」『』、全形逗號句號、書名號《》）按目標語言規範轉換但不得改變層級。"
)
ZH_HK_INSTRUCTIONS = (
    "香港繁體中文源文：字形與用詞為香港規範（如「記憶體」「軟件」「網絡」「的士」），"
    "並可能夾雜粵語書面語（嘅／咗／喺／唔／佢／啲），粵語虛詞須按語義還原為標準書面表達，不得漏譯；"
    "文言虛詞（之／其／者／所／乃／矣）不得當作無義詞刪除；"
    "四字格、成語與典故按原義直譯，不得拆解成解釋性長句；"
    "「不／沒／無／未／非／別／莫／勿／唔」的否定範圍完整保留；"
    "港式標點與中英夾雜的英文詞按原文處理，括註原詞時原樣保留。"
)
KO_INSTRUCTIONS = (
    "韩语源文：助词（은／는／이／가／을／를／에／에서／으로／와／과）标示的格关系与主题／主语区别必须落实，不得只看词序；"
    "敬语阶（합니다／해요／한다／했다）与谦让表达（드리다／모시다）的语用层次在译文中保持学术书面语，不随意口语化；"
    "被动态（-이-／-히-／-기-／-기-）与使动态（-게 하다／-시키다）的方向性必须译出，不得反转；"
    "「안／못／지 않다／없다／아니다／말다」等否定的范围要完整；"
    "汉字词不得直接照搬成中文（如「검토」「대응」需按语境译），韩文谚文不得残留；"
    "分写（띄어쓰기）与助词缩略形式按原词还原后再译，不得把附着成分当独立词。"
)

PROFILES: dict[str, dict[str, Any]] = {
    "en": {
        "code": "en", "label": "英语", "prompt_label": "英文", "locale": "en",
        "instructions": EN_INSTRUCTIONS,
        "negation": r"\b(not|no|never|neither|nor|unless|without|cannot)\b",
        "negation_zh": r"[不无未非没别]|除非|没有|并非",
        "stopwords": EN_STOPWORDS, "demo_terms": EN_DEMO,
        "candidate": r"\b[A-Za-z][A-Za-z0-9]*(?:[- ][A-Za-z][A-Za-z0-9]*){0,2}\b",
        "detect_chars": "", "detect_words": ("the", "and", "of", "is", "that"),
        "number_note": "英语数字 1,000.5",
        "glossary_morph": "英语复数与常见屈折",
        "bcp47": "en", "name_zh": "英语", "native_name": "English",
        "wiki_code": "en", "script_class": "latin", "rtl": False,
        "sentence_end_re": r"[.!?…]+[\"'”’)\]]*",
        "char_ratio_vs_en": 1.0, "opencc_variant": "",
    },
    "fr": {
        "code": "fr", "label": "法语", "prompt_label": "法文", "locale": "fr",
        "instructions": FR_INSTRUCTIONS,
        "negation": r"\b(ne|pas|jamais|aucun|aucune|sans|ni|non|nul|guère|point)\b",
        "negation_zh": r"[不无未非没别]|除非|没有|并非|绝不|毫无",
        "stopwords": FR_STOPWORDS, "demo_terms": FR_DEMO,
        "candidate": r"\b[A-Za-zÀ-ÿŒœ][A-Za-zÀ-ÿŒœ0-9]*(?:[-' ][A-Za-zÀ-ÿŒœ][A-Za-zÀ-ÿŒœ0-9]*){0,2}\b",
        "detect_chars": "éèêàçùœîïôû", "detect_words": ("le", "la", "les", "des", "est", "que", "dans", "pour", "avec", "pas", "aux", "cette"),
        "number_note": "法语数字 1 000,5（空格千分位、逗号小数点）",
        "glossary_morph": "法语性数词尾、-al → -aux、省音形式",
        "bcp47": "fr", "name_zh": "法语", "native_name": "Français",
        "wiki_code": "fr", "script_class": "latin", "rtl": False,
        "sentence_end_re": r"[.!?…]+[\"'»”’)\]]*",
        "char_ratio_vs_en": 1.15, "opencc_variant": "",
    },
    "de": {
        "code": "de", "label": "德语", "prompt_label": "德文", "locale": "de",
        "instructions": DE_INSTRUCTIONS,
        "negation": r"\b(nicht|kein|keine|keinen|keinem|keiner|nie|niemals|ohne|weder|noch|nichts)\b",
        "negation_zh": r"[不无未非没别]|除非|没有|并非|绝不|既不",
        "stopwords": DE_STOPWORDS, "demo_terms": DE_DEMO,
        "candidate": r"\b[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß0-9]*(?:[- ][A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß0-9]*){0,2}\b",
        "detect_chars": "äöüßÄÖÜ", "detect_words": ("der", "die", "das", "und", "ist", "nicht", "mit", "sich", "den", "dem", "auch", "nur"),
        "number_note": "德语数字 1.000,5（句点千分位、逗号小数点）",
        "glossary_morph": "德语变格词尾、复合词、ß/ss 与变元音替换",
        "bcp47": "de", "name_zh": "德语", "native_name": "Deutsch",
        "wiki_code": "de", "script_class": "latin", "rtl": False,
        "sentence_end_re": r"[.!?…]+[\"'»„“”’)\]]*",
        "char_ratio_vs_en": 1.05, "opencc_variant": "",
    },
    "ru": {
        "code": "ru", "label": "俄语", "prompt_label": "俄文", "locale": "ru",
        "instructions": RU_INSTRUCTIONS,
        "negation": r"\b(не|нет|никогда|никто|ничто|ничего|без|нельзя|ни|разу|вовсе)\b",
        "negation_zh": r"[不无未非没别]|除非|没有|并非|绝不|既不|从不",
        "stopwords": RU_STOPWORDS, "demo_terms": RU_DEMO,
        "candidate": r"\b[А-ЯЁ][а-яё0-9]*(?:[- ][А-ЯЁа-яё0-9]+){0,2}\b",
        "detect_chars": "ыэюяёъ", "detect_words": ("и", "в", "не", "что", "это", "как", "на"),
        "detect_script": r"[\u0400-\u04FF]",
        "number_note": "俄语数字 1 000,5（空格千分位、逗号小数点）",
        "glossary_morph": "俄语格词尾、数词变格、完成体／未完成体词形",
        "bcp47": "ru", "name_zh": "俄语", "native_name": "Русский",
        "wiki_code": "ru", "script_class": "cyrillic", "rtl": False,
        "sentence_end_re": r"[.!?…]+[\"'»”’)\]]*",
        "char_ratio_vs_en": 1.1, "opencc_variant": "",
    },
    "ja": {
        "code": "ja", "label": "日语", "prompt_label": "日文", "locale": "ja",
        "instructions": JA_INSTRUCTIONS,
        "negation": r"(ない|ぬ|ません|ではない|じゃない|無い|なし|ず|ことなし)",
        "negation_zh": r"[不无未非没别]|并非|绝不|从未",
        "stopwords": JA_STOPWORDS, "demo_terms": JA_DEMO,
        "candidate": r"[一-龯ぁ-んァ-ヶー]{2,12}",
        "detect_chars": "のにはをがでとですます", "detect_words": (),
        "detect_script": r"[\u3040-\u30ff]",
        "number_note": "日语数字通常使用阿拉伯数字；千分位与小数点按原文数值等价转换",
        "glossary_morph": "日语送假名、片假名表记ゆれ与同音汉字词",
        "bcp47": "ja", "name_zh": "日语", "native_name": "日本語",
        "wiki_code": "ja", "script_class": "ja", "rtl": False,
        "sentence_end_re": r"[。！？!?…]+[」』）)】]*",
        "char_ratio_vs_en": 0.6, "opencc_variant": "",
    },
    "it": {
        "code": "it", "label": "意大利语", "prompt_label": "意大利文", "locale": "it",
        "instructions": IT_INSTRUCTIONS,
        "negation": r"\b(non|né|neppure|nemmeno|senza|nulla|nessuno|nessuna|mai)\b",
        "negation_zh": r"[不无未非没别]|除非|没有|并非|绝不|既不",
        "stopwords": IT_STOPWORDS, "demo_terms": IT_DEMO,
        "candidate": r"\b[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9]*(?:[-' ][A-Za-zÀ-ÿ][A-Za-zÀ-ÿ0-9]*){0,2}\b",
        "detect_chars": "àèéìòù", "detect_words": ("il", "la", "di", "che", "non", "per", "con", "una", "questo", "questa", "sono", "della", "perché", "anche"),
        "number_note": "意大利语数字 1.000,5（句点千分位、逗号小数点）",
        "glossary_morph": "意大利语性数词尾、冠词缩合、复数变化",
        "bcp47": "it", "name_zh": "意大利语", "native_name": "Italiano",
        "wiki_code": "it", "script_class": "latin", "rtl": False,
        "sentence_end_re": r"[.!?…]+[\"'»”’)\]]*",
        "char_ratio_vs_en": 1.1, "opencc_variant": "",
    },
    "es": {
        "code": "es", "label": "西班牙语", "prompt_label": "西班牙文", "locale": "es",
        "instructions": ES_INSTRUCTIONS,
        "negation": r"\b(no|nunca|jamás|nadie|nada|ni|sin|tampoco)\b",
        "negation_zh": r"[不无未非没别]|除非|没有|并非|绝不|既不",
        "stopwords": ES_STOPWORDS, "demo_terms": ES_DEMO,
        "candidate": r"\b[A-Za-zÀ-ÿÑñ][A-Za-zÀ-ÿÑñ0-9]*(?:[-' ][A-Za-zÀ-ÿÑñ][A-Za-zÀ-ÿÑñ0-9]*){0,2}\b",
        "detect_chars": "ñáéíóúü", "detect_words": ("el", "la", "de", "que", "no", "por", "con", "una", "este", "esta", "son", "del", "pero", "también"),
        "number_note": "西班牙语数字 1.000,5（句点千分位、逗号小数点）",
        "glossary_morph": "西班牙语性数词尾、动词变位、ñ 与重音符号",
        "bcp47": "es", "name_zh": "西班牙语", "native_name": "Español",
        "wiki_code": "es", "script_class": "latin", "rtl": False,
        "sentence_end_re": r"[.!?…]+[\"'»”’)\]]*",
        "char_ratio_vs_en": 1.15, "opencc_variant": "",
    },
    # ---------------- Chinese variants (Contract v1) ----------------
    "zh-Hans": {
        "code": "zh-Hans", "label": "简体中文", "prompt_label": "简体中文", "locale": "zh_CN",
        "instructions": ZH_HANS_INSTRUCTIONS,
        "negation": r"(不|没|没有|无|未|非|别|莫|勿|否|并非|从未|绝不|毫无|除非)",
        "negation_zh": r"[不无未非没别]|除非|没有|并非|绝不|毫无",
        "stopwords": ZH_STOPWORDS, "demo_terms": ZH_HANS_DEMO,
        "candidate": r"[\u4e00-\u9fff]{2,12}",
        "detect_chars": "的了是在和与这那", "detect_words": (),
        "detect_script": r"[\u4e00-\u9fff]",
        "number_note": "中文数字（一、二、十、百、千、万、亿）与阿拉伯数字混用；按数值等价转换，不得改变数值",
        "glossary_morph": "简体字形、异体字与同义简称归并",
        "bcp47": "zh-Hans", "name_zh": "简体中文", "native_name": "简体中文",
        "wiki_code": "zh", "script_class": "han", "rtl": False,
        "sentence_end_re": r"[。！？!?…]+[」』）)】]*",
        "char_ratio_vs_en": 0.55, "opencc_variant": "s2t",
    },
    "zh-Hant": {
        "code": "zh-Hant", "label": "繁体中文", "prompt_label": "繁體中文", "locale": "zh_TW",
        "instructions": ZH_HANT_INSTRUCTIONS,
        "negation": r"(不|沒|沒有|無|未|非|別|莫|勿|否|並非|從未|絕不|毫無|除非)",
        "negation_zh": r"[不无未非没别]|除非|没有|并非|绝不|毫无",
        "stopwords": ZH_STOPWORDS, "demo_terms": ZH_HANT_DEMO,
        "candidate": r"[\u4e00-\u9fff]{2,12}",
        "detect_chars": "的了是在和與這那", "detect_words": (),
        "detect_script": r"[\u4e00-\u9fff]",
        "number_note": "中文數字（一、二、十、百、千、萬、億）與阿拉伯數字混用；按數值等價轉換，不得改變數值",
        "glossary_morph": "繁體字形、異體字（裡／裏、為／爲）與同義簡稱歸併",
        "bcp47": "zh-Hant", "name_zh": "繁体中文", "native_name": "繁體中文",
        "wiki_code": "zh", "script_class": "han", "rtl": False,
        "sentence_end_re": r"[。！？!?…]+[」』）)】]*",
        "char_ratio_vs_en": 0.55, "opencc_variant": "t2s",
    },
    "zh-TW": {
        "code": "zh-TW", "label": "繁体中文（台湾）", "prompt_label": "臺灣正體中文", "locale": "zh_TW",
        "instructions": ZH_TW_INSTRUCTIONS,
        "negation": r"(不|沒|沒有|無|未|非|別|莫|勿|否|並非|從未|絕不|毫無|除非)",
        "negation_zh": r"[不无未非没别]|除非|没有|并非|绝不|毫无",
        "stopwords": ZH_STOPWORDS, "demo_terms": ZH_HANT_DEMO,
        "candidate": r"[\u4e00-\u9fff]{2,12}",
        "detect_chars": "的了是在和與這那", "detect_words": (),
        "detect_script": r"[\u4e00-\u9fff]",
        "number_note": "中文數字（一、二、十、百、千、萬、億）與阿拉伯數字混用；按數值等價轉換，不得改變數值",
        "glossary_morph": "臺灣正體字形、臺式用詞（記憶體／軟體／網路）與異體字歸併",
        "bcp47": "zh-TW", "name_zh": "繁体中文（台湾）", "native_name": "繁體中文（臺灣）",
        "wiki_code": "zh", "script_class": "han", "rtl": False,
        "sentence_end_re": r"[。！？!?…]+[」』）)】]*",
        "char_ratio_vs_en": 0.55, "opencc_variant": "tw2s",
    },
    "zh-HK": {
        "code": "zh-HK", "label": "繁体中文（香港）", "prompt_label": "香港繁體中文", "locale": "zh_HK",
        "instructions": ZH_HK_INSTRUCTIONS,
        "negation": r"(不|沒|沒有|無|未|非|別|莫|勿|否|唔|並非|從未|絕不|毫無|除非)",
        "negation_zh": r"[不无未非没别]|除非|没有|并非|绝不|毫无",
        "stopwords": ZH_STOPWORDS, "demo_terms": ZH_HANT_DEMO,
        "candidate": r"[\u4e00-\u9fff]{2,12}",
        "detect_chars": "的了是在和與這那", "detect_words": (),
        "detect_script": r"[\u4e00-\u9fff]",
        "number_note": "中文數字（一、二、十、百、千、萬、億）與阿拉伯數字混用；按數值等價轉換，不得改變數值",
        "glossary_morph": "香港繁體字形、港式用詞（記憶體／軟件／網絡）與粵語虛詞歸併",
        "bcp47": "zh-HK", "name_zh": "繁体中文（香港）", "native_name": "繁體中文（香港）",
        "wiki_code": "zh", "script_class": "han", "rtl": False,
        "sentence_end_re": r"[。！？!?…]+[」』）)】]*",
        "char_ratio_vs_en": 0.55, "opencc_variant": "hk2s",
    },
    # ---------------- Korean ----------------
    "ko": {
        "code": "ko", "label": "韩语", "prompt_label": "韩文", "locale": "ko",
        "instructions": KO_INSTRUCTIONS,
        "negation": r"(안|못|아니|아니다|없다|없|지 않|지않|말다|말|아니라|결코|전혀)",
        "negation_zh": r"[不无未非没别]|并非|绝不|从未|毫无",
        "stopwords": KO_STOPWORDS, "demo_terms": KO_DEMO,
        "candidate": r"[\uac00-\ud7af]{2,12}",
        "detect_chars": "이다는가을를에의", "detect_words": (),
        "detect_script": r"[\uac00-\ud7af]",
        "number_note": "韩语数字 1,000.5（逗号千分位、句点小数点）；汉字数词与阿拉伯数字按数值等价转换",
        "glossary_morph": "韩语助词附着、汉字词同音异形与谚文表记ゆれ",
        "bcp47": "ko", "name_zh": "韩语", "native_name": "한국어",
        "wiki_code": "ko", "script_class": "ko", "rtl": False,
        "sentence_end_re": r"[.!?…]+[\"'”’」』)\]]*",
        "char_ratio_vs_en": 0.9, "opencc_variant": "",
    },
}


def normalize_code(lang: str, *, allow_custom: bool = True,
                   allow_auto: bool = False) -> str:
    """Canonicalise a language code (Contract v1 §1.1).

    * Built-in aliases are mapped case-insensitively (``zh_cn`` -> ``zh-Hans``).
    * ``"auto"`` is returned only when ``allow_auto`` is true.
    * Any other valid BCP-47 tag is returned normalised (``pt-br`` -> ``pt-BR``)
      when ``allow_custom`` is true.
    * Everything else falls back to ``"en"``.
    """
    raw = str(lang or "").strip()
    if not raw:
        return "en"
    key = raw.lower().replace("_", "-")
    if key == "auto":
        return "auto" if allow_auto else "en"
    if key in _LANG_ALIASES:
        return _LANG_ALIASES[key]
    # Built-in codes are matched case-insensitively (zh-hans -> zh-Hans).
    for code in BUILTIN_LANGUAGES:
        if key == code.lower():
            return code
    if allow_custom and _BCP47_RE.match(raw):
        parts = raw.split("-")
        out = [parts[0].lower()]
        for part in parts[1:]:
            if len(part) == 4 and part.isalpha():
                out.append(part.title())          # script subtag: Hans, Hant
            elif len(part) == 2 and part.isalpha():
                out.append(part.upper())          # region subtag: TW, HK, BR
            else:
                out.append(part.lower())
        return "-".join(out)
    return "en"


def _custom_profile(code: str) -> dict[str, Any]:
    """Synthesise a safe fallback profile for a custom BCP-47 tag."""
    base = code.split("-")[0].lower()
    script_class = _CUSTOM_SCRIPT_CLASS.get(base, "other")
    rtl = base in _RTL_BASES
    if script_class == "arabic":
        rtl = True
    if script_class == "han":
        candidate = r"\u4e00-\u9fff"
        detect_script = r"[\u4e00-\u9fff]"
        sentence_end = r"[\u3002\uff01\uff1f!?\u2026]+"
        stop: frozenset[str] = ZH_STOPWORDS
        ratio = 0.55
    elif script_class == "ja":
        candidate = r"\u3040-\u30ff\u4e00-\u9fff"
        detect_script = r"[\u3040-\u30ff]"
        sentence_end = r"[\u3002\uff01\uff1f!?\u2026]+"
        stop = JA_STOPWORDS
        ratio = 0.6
    elif script_class == "ko":
        candidate = r"\uac00-\ud7af"
        detect_script = r"[\uac00-\ud7af]"
        sentence_end = r"[.!?\u2026]+"
        stop = KO_STOPWORDS
        ratio = 0.9
    elif script_class == "cyrillic":
        candidate = r"\u0400-\u04ff"
        detect_script = r"[\u0400-\u04ff]"
        sentence_end = r"[.!?\u2026]+"
        stop = frozenset()
        ratio = 1.1
    elif script_class == "arabic":
        candidate = r"\u0600-\u06ff"
        detect_script = r"[\u0600-\u06ff]"
        sentence_end = r"[.!?\u061f\u06d4\u2026]+"
        stop = frozenset()
        ratio = 1.0
    else:
        candidate = r"[^\W\d_]{2,24}"
        detect_script = ""
        sentence_end = r"[.!?\u2026]+"
        stop = frozenset()
        ratio = 1.0
    return {
        "code": code, "bcp47": code, "label": code, "name_zh": code,
        "prompt_label": code, "native_name": code, "wiki_code": base,
        "locale": code, "script_class": script_class, "rtl": rtl,
        "instructions": (f"{code} 源文：按该语言的语法与语用规范直译，"
                         "不得省略否定、限定与指代关系；专有名词与原文形式原样保留。"),
        "negation": r"(?!)",
        "negation_zh": r"[不无未非没别]|除非|没有|并非|绝不|毫无",
        "stopwords": stop, "demo_terms": {},
        "candidate": candidate,
        # Safe recall triggers so callers never hit a missing key.
        "recall": {
            "negation": r"(?!)",
            "pronoun": r"(?!)",
            "crossref": r"(?!)",
            "quantifier": r"(?!)",
        },
        "detect_chars": "", "detect_words": (),
        "detect_script": detect_script,
        "number_note": "按原文数值等价转换，不得改变数值或单位",
        "glossary_morph": "该语言的屈折与表记变体",
        "sentence_end_re": sentence_end,
        "char_ratio_vs_en": ratio,
        "opencc_variant": "",
    }


def profile(lang: str) -> dict[str, Any]:
    """Profile for ``lang``; synthesises a safe fallback for custom BCP-47."""
    code = normalize_code(lang)
    found = PROFILES.get(code)
    if found is not None:
        return found
    if code == "auto":
        return PROFILES["en"]
    return _custom_profile(code)


def target_profile(lang: str) -> dict[str, Any]:
    """Profile for a *target* language (``"auto"`` is not a valid target)."""
    code = normalize_code(lang, allow_auto=False)
    return profile(code)


def is_chinese_variant(lang: str) -> bool:
    return normalize_code(lang) in CHINESE_VARIANTS


def is_chinese_script_pair(source_lang: str, target_lang: str) -> bool:
    """True iff both sides are Chinese variants and they differ."""
    src = normalize_code(source_lang)
    tgt = normalize_code(target_lang)
    return (src in CHINESE_VARIANTS and tgt in CHINESE_VARIANTS and src != tgt)


def detect_script_match(text: str, lang: str) -> bool:
    """Does ``text`` contain characters of the script used by ``lang``?"""
    value = str(text or "")
    if not value.strip():
        return False
    script_class = str(profile(lang).get("script_class") or "other")
    probe = _SCRIPT_PROBES.get(script_class)
    if probe is None:
        return True
    return bool(probe.search(value))


def list_languages(ui_language: str = "zh-Hans") -> list[dict[str, Any]]:
    """Metadata for all 12 built-in languages (UI-language aware labels)."""
    ui = normalize_code(ui_language)
    out: list[dict[str, Any]] = []
    for code in BUILTIN_LANGUAGES:
        p = PROFILES[code]
        label_text = p["label"] if ui.startswith("zh") else p["native_name"]
        out.append({
            "code": code,
            "bcp47": p["bcp47"],
            "label": label_text,
            "name_zh": p["name_zh"],
            "native_name": p["native_name"],
            "script_class": p["script_class"],
            "rtl": bool(p["rtl"]),
            "is_chinese_variant": code in CHINESE_VARIANTS,
        })
    return out


def label(lang: str) -> str:
    return profile(lang)["label"]


def negation_pattern(lang: str) -> re.Pattern[str]:
    return re.compile(profile(lang)["negation"], re.I)


def negation_zh_pattern(lang: str) -> re.Pattern[str]:
    return re.compile(profile(lang)["negation_zh"])


def stopwords(lang: str) -> frozenset[str]:
    return profile(lang)["stopwords"]


def candidate_pattern(lang: str) -> re.Pattern[str]:
    return re.compile(profile(lang)["candidate"])


def demo_terms(lang: str) -> dict[str, str]:
    return dict(profile(lang)["demo_terms"])


def _target_line(target_lang: str) -> str:
    tp = target_profile(target_lang)
    return f"【目标语言】{tp['name_zh']}（{tp['bcp47']}）"


def system_block(source_lang: str, target_lang: str = DEFAULT_TARGET, *,
                 ui_language: str = DEFAULT_UI_LANGUAGE) -> str:
    """Source-language guidance block; target language is rendered dynamically."""
    p = profile(source_lang)
    tp = target_profile(target_lang)
    return (f"【源语言】{p['label']}（{p['bcp47']}）；{_target_line(target_lang)}。\n"
            f"Target output language: {tp['native_name']} ({tp['bcp47']}).\n"
            f"【该语言的直译要点】{p['instructions']}\n"
            f"【数字格式】{p['number_note']}；只做数值等价转换，不得改变数值或单位。\n"
            f"【术语形态】识别术语时按「{p['glossary_morph']}」处理表面变体，同一概念全书用同一译法。")


def term_system(source_lang: str, target_lang: str = DEFAULT_TARGET, *,
                ui_language: str = DEFAULT_UI_LANGUAGE) -> str:
    p = profile(source_lang)
    tp = target_profile(target_lang)
    return f"""你是一本学术／专业{p['label']}著作的术语整理助手。只输出严格 JSON 对象，不要输出 JSON 以外的任何内容。

任务：从给定的全书抽样原文中，挑出真正出现的专业术语、核心概念、专有名词（含人名、书名、机构名），并给出{tp['name_zh']}译法。
Target output language: {tp['native_name']} ({tp['bcp47']}).

规则：
- 只收录原文里真实出现的词或短语，不得臆造、不得补充你的世界知识、不得收录原文没有的概念。
- 译法采用该学科长期通行、稳定的译法；不确定时给最稳妥的直译，不要写解释或多种备选。
- 原词须保留 {p['label']} 的变音符号、大小写与复合词形式（例如 ß、é、œ、德语名词大写），不得改写或拉丁化。
- 按「{p['glossary_morph']}」归并同一概念的表面变体；同一概念只出现一次，最多 100 条，按重要性排序。
- 不要输出编号、脚注序号、URL、纯数字。
- target 必须是{tp['name_zh']}词或短语，不要留空。

输出格式：{{"terms": [{{"source": "原文术语", "target": "{tp['name_zh']}译法", "note": ""}}]}}"""


# ---------------- outline / graded-recall triggers ----------------

_BASE_WORD = r"A-Za-zÀ-ÿŒœÄÖÜäöüßА-Яа-яЁёぁ-んァ-ヶー'-"

RECALL: dict[str, dict[str, str]] = {
    "en": {
        "negation": r"\b(not|never|neither|nor|unless|without|cannot|only if|"
                    r"if and only if|more than|less than|no more than|at least|"
                    r"except|provided that)\b",
        "pronoun": r"\b(it|they|this|that|these|those|such|the former|the latter|"
                   r"the same|ibid)\b",
        "crossref": r"(see (above|below|infra|supra)|cf\.|op\. cit\.|loc\. cit\.|"
                    r"as we (saw|shall see)|in the (previous|following|next) chapter|[“\"])",
        "quantifier": r"\b(than|percent|%|ratio)\b",
    },
    "fr": {
        "negation": r"\b(ne|pas|jamais|aucun|aucune|sans|ni|non|nul|guère|point|"
                    r"à moins que|sauf|au moins|au plus|plus de|moins de|sinon)\b",
        "pronoun": r"\b(il|elle|ils|elles|ce|cette|ces|celui|celle|ceux|cela|y|en|"
                   r"dont|lequel|laquelle|ibid)\b",
        "crossref": r"(voir (ci-dessus|ci-dessous|supra|infra)|cf\.|op\. cit\.|"
                    r"loc\. cit\.|comme nous (l'avons vu|le verrons)|chapitre "
                    r"(précédent|suivant)|[«“\"])",
        "quantifier": r"\b(que|pour cent|%|rapport|proportion)\b",
    },
    "de": {
        "negation": r"\b(nicht|kein|keine|keinen|keinem|keiner|nie|niemals|ohne|"
                    r"weder|noch|nichts|außer|es sei denn|mindestens|höchstens|"
                    r"mehr als|weniger als)\b",
        "pronoun": r"\b(es|er|sie|dies|diese|dieser|jene|jener|derselbe|dasselbe|"
                   r"deren|dessen|ebd)\b",
        "crossref": r"(siehe (oben|unten)|vgl\.|a\. a\. O\.|wie wir (sahen|sehen werden)|"
                    r"im (vorigen|folgenden|nächsten) Kapitel|[„“\"])",
        "quantifier": r"\b(als|Prozent|%|Verhältnis|Anteil)\b",
    },
    "ru": {
        "negation": r"\b(не|нет|никогда|никто|ничто|ничего|без|нельзя|ни|разу|вовсе|кроме)\b",
        "pronoun": r"\b(он|она|оно|они|этот|эта|это|эти|тот|та|те|там|тогда)\b",
        "crossref": r"(см\. (выше|ниже)|там же|указ\. соч\.|как мы (видели|увидим)|в (предыдущей|следующей) главе|[«“\"])",
        "quantifier": r"\b(чем|процент|%|отношение|доля)\b",
    },
    "ja": {
        "negation": r"(ない|ぬ|ません|ではない|じゃない|無い|なし|ず|ことなし)",
        "pronoun": r"(これ|それ|あれ|この|その|あの|ここ|そこ|同様|前述)",
        "crossref": r"(前章|次章|上記|下記|前述|後述|参照|[「『])",
        "quantifier": r"(より|パーセント|%|比率|割合)",
    },
    "it": {
        "negation": r"\b(non|né|neppure|nemmeno|senza|nulla|nessuno|nessuna|mai|tranne)\b",
        "pronoun": r"\b(egli|ella|esso|essa|essi|esse|questo|questa|quello|quella|ne|ci|lo|la|li|le)\b",
        "crossref": r"(vedi (sopra|sotto)|cfr\.|op\. cit\.|come (abbiamo visto|vedremo)|capitolo (precedente|seguente)|[«“\"])",
        "quantifier": r"\b(che|per cento|%|rapporto|proporzione)\b",
    },
    "es": {
        "negation": r"\b(no|nunca|jamás|nadie|nada|ni|sin|tampoco|excepto)\b",
        "pronoun": r"\b(él|ella|ellos|ellas|esto|esta|estos|estas|eso|esa|aquello|se|lo|la|los|las)\b",
        "crossref": r"(véase (arriba|abajo)|cfr\.|op\. cit\.|como (vimos|veremos)|capítulo (anterior|siguiente)|[«“\"])",
        "quantifier": r"\b(que|por ciento|%|relación|proporción)\b",
    },
    "zh-Hans": {
        "negation": r"(不|没|没有|无|未|非|别|莫|勿|否|并非|从未|绝不|毫无|除非|至少|至多|多于|少于|除了)",
        "pronoun": r"(它|它们|他|他们|她|她们|这|那|这些|那些|此|该|其|上述|前者|后者|同上)",
        "crossref": r"(参见|见上|见下|见前|见后|如前所述|下文|上文|同上|前章|后章|下一章|上一章|[「『《“])",
        "quantifier": r"(比|百分比|%|比例|比率|占比)",
    },
    "zh-Hant": {
        "negation": r"(不|沒|沒有|無|未|非|別|莫|勿|否|並非|從未|絕不|毫無|除非|至少|至多|多於|少於|除了)",
        "pronoun": r"(它|它們|他|他們|她|她們|這|那|這些|那些|此|該|其|上述|前者|後者|同上)",
        "crossref": r"(參見|見上|見下|見前|見後|如前所述|下文|上文|同上|前章|後章|下一章|上一章|[「『《“])",
        "quantifier": r"(比|百分比|%|比例|比率|佔比)",
    },
    "zh-TW": {
        "negation": r"(不|沒|沒有|無|未|非|別|莫|勿|否|並非|從未|絕不|毫無|除非|至少|至多|多於|少於|除了)",
        "pronoun": r"(它|它們|他|他們|她|她們|這|那|這些|那些|此|該|其|上述|前者|後者|同上)",
        "crossref": r"(參見|見上|見下|見前|見後|如前所述|下文|上文|同上|前章|後章|下一章|上一章|[「『《“])",
        "quantifier": r"(比|百分比|%|比例|比率|佔比)",
    },
    "zh-HK": {
        "negation": r"(不|沒|沒有|無|未|非|別|莫|勿|否|唔|並非|從未|絕不|毫無|除非|至少|至多|多於|少於|除了)",
        "pronoun": r"(它|它們|他|他們|她|她們|這|那|這些|那些|此|該|其|上述|前者|後者|同上)",
        "crossref": r"(參見|見上|見下|見前|見後|如前所述|下文|上文|同上|前章|後章|下一章|上一章|[「『《“])",
        "quantifier": r"(比|百分比|%|比例|比率|佔比)",
    },
    "ko": {
        "negation": r"(안|못|아니|아니다|없다|없|지 않|지않|말다|아니라|결코|전혀|제외|적어도|최대)",
        "pronoun": r"(그것|이것|저것|그|그녀|그들|이|저|위|아래|전자|후자|같은)",
        "crossref": r"(참조|위 참조|아래 참조|앞서|뒤에서|전 장|다음 장|이전 장|[「『《“])",
        "quantifier": r"(보다|퍼센트|%|비율|비례)",
    },
}


_CJK_WORD = r"\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af"


def recall_patterns(lang: str) -> dict[str, re.Pattern[str]]:
    """Compiled, language-specific triggers for outline recall and word indexing.

    Never raises ``KeyError``: Chinese variants fall back to the ``zh-Hans``
    trigger set, Korean to ``ko``, and custom BCP-47 tags to a generic set.
    """
    code = normalize_code(lang)
    r = RECALL.get(code)
    if r is None:
        if code in CHINESE_VARIANTS:
            r = RECALL["zh-Hans"]
        elif code == "ko":
            r = RECALL["ko"]
        else:
            r = {
                "negation": r"(?!)",
                "pronoun": r"(?!)",
                "crossref": r"(?!)",
                "quantifier": r"(?!)",
            }
    word = (r"[" + _CJK_WORD + r"]{2,}"
            if code in CHINESE_VARIANTS or code in ("ja", "ko")
            else r"[" + _BASE_WORD + r"][" + _BASE_WORD + r"]{3,}")
    return {
        "negation": re.compile(r["negation"], re.I),
        "pronoun": re.compile(r["pronoun"], re.I),
        "crossref": re.compile(r["crossref"], re.I),
        "quantifier": re.compile(r["quantifier"], re.I),
        "word": re.compile(word),
    }


def title_system(lang: str) -> str:
    p = profile(lang)
    return (f"你在为一本{p['label']}专业著作建立「标题预期卡」。只输出 JSON：\n"
            '{"scope":"本章主题范围","questions":["标题承诺要回答的问题"],'
            '"expected_claims":["预期论断"],'
            f'"concepts":["本章核心概念{p["label"]}原形"],"relation":"与前后章的关系"}}\n'
            "不要读正文细节，不要添加原文没有的观点，不要输出 JSON 以外内容。")


_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af]")


def _han_variant(sample: str) -> str:
    """zh-Hans vs zh-Hant by simplified<->traditional conversion distance."""
    try:
        from app.chinese import convert  # local import: avoid import cycles
    except Exception:  # pragma: no cover - converter unavailable
        return "zh-Hans"
    try:
        to_trad = convert(sample, "s2t") or ""
        to_simp = convert(sample, "t2s") or ""
    except Exception:  # pragma: no cover - converter failure
        return "zh-Hans"
    diff_trad = sum(1 for a, b in zip(sample, to_trad) if a != b)
    diff_simp = sum(1 for a, b in zip(sample, to_simp) if a != b)
    if diff_trad > diff_simp:
        return "zh-Hans"
    if diff_simp > diff_trad:
        return "zh-Hant"
    return "zh-Hans"


def detect(text: str) -> dict[str, Any]:
    """Cheap, advisory language guess. Never silently overrides a user choice."""
    low = (text or "")[:20000].lower()
    scores: dict[str, float] = {}
    for code, p in PROFILES.items():
        chars = sum(low.count(c) for c in p["detect_chars"]) if p["detect_chars"] else 0
        words = sum(len(re.findall(r"\b" + re.escape(w) + r"\b", low))
                    for w in p["detect_words"])
        script = 0
        if p.get("detect_script"):
            script = len(re.findall(p["detect_script"], low))
        scores[code] = words + chars * 0.6 + script * (0.25 if code == "ru" else 0.8)
    best = max(scores, key=lambda k: scores[k])
    total = sum(scores.values()) or 1.0
    confidence = round(scores[best] / total, 3)
    result: dict[str, Any] = {"suggested": best, "confidence": confidence, "scores": {
        k: round(v, 2) for k, v in scores.items()}}
    # --- Contract v1 §1.1: CJK script disambiguation -----------------------
    sample = (text or "")[:20000]
    han = len(_HAN_RE.findall(sample))
    kana = len(_KANA_RE.findall(sample))
    hangul = len(_HANGUL_RE.findall(sample))
    if hangul and hangul >= max(han, kana):
        result["suggested"] = "ko"
        result["confidence"] = round(max(confidence, 0.9), 3)
    elif han and han > (kana + hangul) * 2:
        variant = _han_variant(sample)
        result["suggested"] = variant
        result["confidence"] = round(max(confidence, 0.9), 3)
    result["label"] = label(result["suggested"])
    return result


# ---------------- term morphology ----------------

_LATIN_CHAR = r"A-Za-zÀ-ÿŒœÄÖÜäöüß"
_CYRILLIC_CHAR = r"А-Яа-яЁё"
_KANA_CHAR = r"ぁ-んァ-ヶー"


def _word_variant(word: str, lang: str) -> str:
    """Regex body for a single word in the given language."""
    if lang == "ru":
        stem = word
        if stem.endswith(("ь", "й", "а", "я")):
            stem = stem[:-1]
        return re.escape(stem) + r"(?:ь|и|я|ю|е|у|ом|ем|ы|ов|ев|ами|ями|ах|ях|ой|ей|ый|ий|ого|его)?"
    if lang == "it":
        return re.escape(word) + r"(?:[aeiou]|i|he|hi)?"
    if lang == "es":
        return re.escape(word) + r"(?:[aeiou]|es|s)?"
    if lang == "ja":
        return re.escape(word)
    if lang == "en":
        if len(word) > 2 and word.endswith("y"):
            return re.escape(word[:-1]) + r"(?:y|ies)"
        return re.escape(word) + r"(?:s|es|ies|ed|ing)?"
    if lang == "fr":
        base = re.escape(word).replace(r"\'", "'")
        if len(word) > 3 and word.endswith("al"):
            return re.escape(word[:-2]) + r"(?:al|aux)"
        if len(word) > 3 and word.endswith("eur"):
            return re.escape(word[:-3]) + r"(?:eur|euse|eurs|euses)"
        if len(word) > 3 and word.endswith("eux"):
            return re.escape(word[:-3]) + r"(?:eux|euse|euses)"
        if len(word) > 2 and word.endswith("if"):
            return re.escape(word[:-2]) + r"(?:if|ive|ives|ifs)"
        if len(word) > 2 and word.endswith("er"):
            return re.escape(word[:-2]) + r"(?:er|ère|ers|ères|é|ée|és|ées)"
        if len(word) > 2 and word.endswith("el"):
            return re.escape(word[:-2]) + r"(?:el|elle|els|elles)"
        return base + r"(?:e?s|x|es)?"
    # German: compounds, declension endings, orthographic variants.
    v = re.escape(word)
    for a, b in (("ß", r"(?:ß|ss)"), ("ä", r"(?:ä|ae)"), ("ö", r"(?:ö|oe)"),
                 ("ü", r"(?:ü|ue)"), ("Ä", r"(?:Ä|Ae)"), ("Ö", r"(?:Ö|Oe)"),
                 ("Ü", r"(?:Ü|Ue)")):
        v = v.replace(a, b)
    return v + r"(?:e|en|er|es|em|n|s|in|innen|chen|lein)?"


def _plain_variant(word: str, lang: str) -> str:
    """Non-final words keep their spelling; only orthographic variants apply."""
    v = re.escape(word)
    if lang in ("fr", "it", "es", "ru", "ja"):
        return v
    if lang == "de":
        for a, b in (("ß", r"(?:ß|ss)"), ("ä", r"(?:ä|ae)"), ("ö", r"(?:ö|oe)"),
                     ("ü", r"(?:ü|ue)"), ("Ä", r"(?:Ä|Ae)"), ("Ö", r"(?:Ö|Oe)"),
                     ("Ü", r"(?:Ü|Ue)")):
            v = v.replace(a, b)
    return v


def term_pattern(source: str, lang: str = "en") -> re.Pattern[str]:
    """Match a term plus harmless surface variants in the source language."""
    code = normalize_code(lang)
    if code in ("ja", "ko") or code.startswith("zh"):
        raw = (source or "").strip()
        return re.compile(re.escape(raw)) if raw else re.compile(r"(?!)")
    words = [w for w in re.split(r"[\s\-]+", (source or "").strip()) if w]
    if not words:
        return re.compile(r"(?!)")
    sep = r"[\s\-]*" if code == "de" else (
        r"[\s\-']*" if code in ("fr", "it", "es") else r"[\s\-]+")
    parts = [_plain_variant(w, code) for w in words[:-1]]
    last = words[-1]
    if code == "en" and len(last) > 2 and last.endswith("y"):
        parts.append(re.escape(last[:-1]) + r"(?:y|ies)")
    else:
        parts.append(_word_variant(last, code))
    core = sep.join(parts)
    return re.compile(r"(?<![0-9" + _LATIN_CHAR + _CYRILLIC_CHAR + r"])" + core
                      + r"(?![0-9" + _LATIN_CHAR + _CYRILLIC_CHAR + r"])", re.I)


_NUMBER_RE = re.compile(r"\d[\d.,\s']*\d|\d")


def numbers(text: str, lang: str = "en") -> set[str]:
    """Comparable numeric tokens; fr/de use space or dot as group separator."""
    out: set[str] = set()
    for m in _NUMBER_RE.finditer(text or ""):
        raw = m.group(0).strip()
        code = normalize_code(lang)
        if code in ("en", "ja", "ko") or code.startswith("zh"):
            cleaned = raw.replace(",", "").replace(" ", "")
        else:
            cleaned = raw.replace(" ", "").replace(".", "").replace("'", "").replace(",", ".")
        try:
            out.add(str(float(cleaned)))
        except ValueError:
            out.add(re.sub(r"\s+", "", raw))
    return out
