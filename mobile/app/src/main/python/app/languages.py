"""Source-language profiles for the English / French / German pipelines.

The target stays Simplified Chinese. Everything that used to be hard-coded for
English (prompt wording, negation checks, number formats, term morphology,
stopwords, offline demo terms) now comes from a profile, so adding a language
later is a data change rather than a rewrite of rules/glossary/termbook/qa.
"""
from __future__ import annotations

import re
from typing import Any

SUPPORTED: tuple[str, ...] = ("en", "fr", "de", "ru", "ja", "it", "es")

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
    },
}


def normalize_code(lang: str) -> str:
    code = str(lang or "en").strip().lower()
    return code if code in PROFILES else "en"


def profile(lang: str) -> dict[str, Any]:
    return PROFILES[normalize_code(lang)]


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


def system_block(lang: str) -> str:
    p = profile(lang)
    return (f"【源语言】{p['label']}（{p['code']}）；【目标语言】简体中文（zh-Hans）。\n"
            f"【该语言的直译要点】{p['instructions']}\n"
            f"【数字格式】{p['number_note']}；只做数值等价转换，不得改变数值或单位。\n"
            f"【术语形态】识别术语时按「{p['glossary_morph']}」处理表面变体，同一概念全书用同一译法。")


def term_system(lang: str) -> str:
    p = profile(lang)
    return f"""你是一本学术／专业{p['label']}著作的术语整理助手。只输出严格 JSON 对象，不要输出 JSON 以外的任何内容。

任务：从给定的全书抽样原文中，挑出真正出现的专业术语、核心概念、专有名词（含人名、书名、机构名），并给出简体中文译法。

规则：
- 只收录原文里真实出现的词或短语，不得臆造、不得补充你的世界知识、不得收录原文没有的概念。
- 译法采用该学科长期通行、稳定的译法；不确定时给最稳妥的直译，不要写解释或多种备选。
- 原词须保留 {p['label']} 的变音符号、大小写与复合词形式（例如 ß、é、œ、德语名词大写），不得改写或拉丁化。
- 按「{p['glossary_morph']}」归并同一概念的表面变体；同一概念只出现一次，最多 100 条，按重要性排序。
- 不要输出编号、脚注序号、URL、纯数字。
- target 必须是简体中文词或短语，不要留空。

输出格式：{{"terms": [{{"source": "原文术语", "target": "简体中文译法", "note": ""}}]}}"""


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
}


def recall_patterns(lang: str) -> dict[str, re.Pattern[str]]:
    """Compiled, language-specific triggers for outline recall and word indexing."""
    code = normalize_code(lang)
    r = RECALL[code]
    return {
        "negation": re.compile(r["negation"], re.I),
        "pronoun": re.compile(r["pronoun"], re.I),
        "crossref": re.compile(r["crossref"], re.I),
        "quantifier": re.compile(r["quantifier"], re.I),
        "word": re.compile(r"[" + _BASE_WORD + r"][" + _BASE_WORD + r"]{3,}"),
    }


def title_system(lang: str) -> str:
    p = profile(lang)
    return (f"你在为一本{p['label']}专业著作建立「标题预期卡」。只输出 JSON：\n"
            '{"scope":"本章主题范围","questions":["标题承诺要回答的问题"],'
            '"expected_claims":["预期论断"],'
            f'"concepts":["本章核心概念{p["label"]}原形"],"relation":"与前后章的关系"}}\n'
            "不要读正文细节，不要添加原文没有的观点，不要输出 JSON 以外内容。")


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
    return {"suggested": best, "confidence": confidence, "scores": {
        k: round(v, 2) for k, v in scores.items()}}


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
    if code == "ja":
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
        if code in ("en", "ja"):
            cleaned = raw.replace(",", "").replace(" ", "")
        else:
            cleaned = raw.replace(" ", "").replace(".", "").replace("'", "").replace(",", ".")
        try:
            out.add(str(float(cleaned)))
        except ValueError:
            out.add(re.sub(r"\s+", "", raw))
    return out
