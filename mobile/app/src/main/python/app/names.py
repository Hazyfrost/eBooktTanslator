"""Chinese renderings for person names (opt-in network lookup).

Privacy scope: only the *name string* is sent to Wikipedia / Wikidata / a
general web search. No book text, chapter, context or key ever leaves the
machine for this module. The whole feature can be switched off per book; when
it is off, or when every source fails, the Latin name is kept verbatim.

This is a *name-rendering* aid, not a fact-checking tool: results never change
the proposition in the source text, and a low-confidence web hit is presented
to the user as a suggestion rather than an authority.

Lookup order is cheapest-and-most-trustworthy first; the network is a last
resort, not the default:
    0. local dictionary of collective labels (peoples / parties / religions)
       and the standard Simplified-Chinese name table -- NO network request;
    1. English Wikipedia -> Chinese langlink (most reliable online source)
    2. Wikidata entity search -> Chinese label
    3. Chinese Wikipedia search -> Chinese article title
    4. General web search (opt-in fallback) -> nearby Chinese name
    5. Nothing reliable found -> keep the Latin original verbatim

Candidate detection deliberately does NOT treat a capitalised word as a name.
A sentence-initial ``According`` / ``Accordingly`` is an ordinary adverb, not
a person: querying it wastes time and, worse, caching it as "keep the Latin
original" actively tells the model to leave English in the translation. A
candidate must survive a stop-word check, a word-shape check and (for a single
word) a positive-evidence check before it is ever looked up.
"""
from __future__ import annotations

import concurrent.futures
import html
import os
import re
import time
from datetime import datetime
from typing import Any

import httpx

from . import connections, languages, store

CJK = r"\u4e00-\u9fff"
CJK_NAME_RE = re.compile("[" + CJK + r"·]{2,20}")
LATIN_NAME_RE = re.compile(
    r"\b([A-ZÀ-Þ][a-zà-ÿß'’\-]{2,}(?:[\s\-][A-ZÀ-Þ][a-zà-ÿß'’\-]{2,}){0,2})\b"
)
TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")

def wiki_api(wiki_code: str = "zh") -> str:
    """API endpoint for a Wikipedia edition (Contract v3 §3.6).

    ``wiki_code`` comes from ``languages.target_profile(...)["wiki_code"]``, so
    a non-Chinese target (fr/de/ja/ko/custom BCP-47) queries its own edition
    instead of the hardcoded Chinese one.
    """
    return f"https://{wiki_code or 'zh'}.wikipedia.org/w/api.php"


ENWIKI = "https://en.wikipedia.org/w/api.php"
ZHWIKI = wiki_api("zh")
WIKIDATA = "https://www.wikidata.org/w/api.php"
WEB_SEARCHES = (
    ("DuckDuckGo", "https://html.duckduckgo.com/html/", "q"),
    ("Bing", "https://www.bing.com/search", "q"),
)

# Wikimedia's robot policy rejects generic/absent User-Agents with HTTP 403.
# Only the name string is ever sent, so this UA carries no user identity.
WIKI_UA = os.getenv(
    "ET_WIKI_UA",
    "EbookTranslator/0.4 (local personal translation workbench; mailto:local@localhost) python-httpx",
)

NON_PERSON = {
    "the", "this", "that", "these", "those", "however", "therefore", "moreover",
    "chapter", "figure", "table", "appendix", "introduction", "conclusion",
    "university", "press", "journal", "review", "society", "institute",
    "edition", "volume", "vol", "part", "book", "edition", "chapter", "note",
    "london", "paris", "berlin", "moscow", "oxford", "cambridge", "new york",
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "congress", "committee", "party", "state", "government", "ministry",
    "ibid", "op", "cit", "see", "also", "above", "below", "such", "thus",
    # Sentence-initial adverbs / connectives are the classic false positive:
    # "According to Marx ..." used to send "According" to Wikipedia and then
    # cache it as a name that must stay in Latin. None of these are people.
    "according", "accordingly", "additionally", "afterwards", "again",
    "among", "amongst", "another", "anyone", "anything", "anywhere",
    "around", "aside", "because", "before", "behind", "besides", "beyond",
    "bureaucratic", "code", "affairs", "consumption", "petroleum", "industry",
    "machine", "building", "household", "means", "salaried", "manual",
    "briefly", "certainly", "concerning", "consequently", "considering",
    "despite", "different", "during", "especially", "essential", "etc",
    "eventually", "evidently", "exactly", "except", "finally", "further",
    "furthermore", "generally", "given", "hence", "historically", "ideally",
    "importantly", "indeed", "instead", "interestingly", "likewise", "mainly",
    "meanwhile", "moreover", "namely", "nevertheless", "notably", "obviously",
    "otherwise", "overall", "particularly", "perhaps", "possibly", "precisely",
    "primarily", "probably", "rather", "regarding", "respectively", "secondly",
    "similarly", "specifically", "still", "subsequently", "suppose", "surely",
    "therefore", "thirdly", "throughout", "toward", "towards", "typically",
    "ultimately", "unless", "until", "usually", "whereas", "whether", "without",
    # Common place / institution fragments that survive as single words.
    "new", "york", "city", "united", "states", "north", "south", "east",
    "west", "central", "national", "international", "academy", "school",
    "college", "museum", "library", "house", "company", "corporation",
    # Publishing / study-guide boilerplate is not a person. A real run on the
    # Communist Manifesto sent "Study Guides" to Wikipedia and cached the
    # Chinese title of an unrelated mountain pass as its "rendering".
    "study", "studies", "guide", "guides", "handbook", "manual", "series",
    "publisher", "publishing", "books", "bookcaps", "caps", "resource",
    "resources", "summary", "summaries", "overview", "companion", "course",
    # "the Powers of old Europe": a capitalised political common noun, not a
    # surname. It was cached as keep-original and then flagged as a name issue
    # even though 「势力」 was the correct rendering.
    "powers", "peoples", "classes", "nations", "statesmen",
    "trades", "union", "unions", "guilds", "young", "saints",
}

# Adverb / adjective / abstract-noun shapes. A capitalised word ending in one
# of these is virtually never a surname in the target disciplines. Keep "-ly"
# and "-tion" here: they are what makes "Accordingly" and "Condition" fail
# the person test even when a stop-word list misses them.
NON_NAME_SUFFIXES = (
    "ingly", "edly", "ly", "ing", "ed", "tion", "sion", "ment", "ness",
    "ity", "ous", "ive", "ful", "less", "able", "ible", "ical", "ism",
    "ist", "ists", "ics", "ology", "ography", "ancy", "ency", "ance", "ence",
    "ians", "ites", "ship", "hood", "ward", "wards", "wise", "like", "ern",
)

# A multi-word capitalised phrase is a *topic* far more often than a person.
# A real run cached "Prison Reform", "Home Colonies", "Human Nature",
# "Mother Church", "German Philistines", "French Legitimists" and
# "Little Icaria" as "keep the Latin original" and then produced dozens of
# bogus report hints. This list is curated and deliberately avoids ambiguous
# surnames (Cliff, Hill, Wood, Stone, Price, Church, Young, King, Bishop…), so
# real names such as "Tony Cliff" keep working.
NON_PERSON_PHRASE_WORDS = frozenset({
    # abstract / institutional heads
    "reason", "nature", "human", "reform", "colonies", "colony", "home",
    "prison", "church", "state", "party", "government", "system", "movement",
    "revolution", "war", "peace", "plan", "policy", "programme", "program",
    "class", "classes", "capital", "labour", "labor", "market", "industry",
    "trade", "production", "crisis", "history", "society", "economy",
    "culture", "science", "literature", "language", "law", "order", "power",
    "freedom", "liberty", "justice", "truth", "mind", "body", "life", "death",
    "love", "hope", "fear", "god", "bible", "spirit", "idea", "theory",
    "question", "problem", "answer", "fact", "value", "money", "work",
    "people", "nation", "country", "city", "town", "village", "family",
    "child", "children", "comrade", "comrades", "manifesto", "press",
    "university", "institute", "review", "journal", "council", "congress",
    "parliament", "assembly", "committee", "commission", "ministry",
    "department", "bureau", "office", "agency", "bank", "company",
    "corporation", "firm", "factory", "mill", "mine", "farm", "school",
    "college", "academy", "museum", "library", "hospital", "court", "army",
    "navy", "police", "guard", "front", "league", "alliance", "bloc", "camp",
    "wing", "faction", "group", "section", "branch", "unit", "paper",
    "magazine", "newspaper", "bulletin", "notes", "works",
    # adjectives and quantifiers that never start a Western personal name
    "little", "great", "new", "old", "young", "modern", "ancient", "early",
    "later", "classical", "medieval", "industrial", "agrarian", "urban",
    "rural", "national", "international", "foreign", "domestic", "internal",
    "external", "public", "private", "common", "general", "special", "total",
    "whole", "main", "chief", "principal", "central", "local", "regional",
    "federal", "imperial", "colonial", "feudal", "capitalist", "socialist",
    "communist", "bourgeois", "proletarian", "revolutionary", "democratic",
    "liberal", "conservative", "radical", "moderate", "progressive",
    "reactionary", "utopian", "scientific", "critical", "true", "false",
    "real", "ideal", "abstract", "concrete", "formal", "material",
    "spiritual", "natural", "social", "political", "economic", "historical",
    "philosophical", "religious", "moral", "legal", "military", "civil",
    "soviet", "workers", "peasants", "masses", "proletariat", "bourgeoisie",
    "aristocracy", "intelligentsia", "petty", "small", "large", "big",
    "first", "second", "third", "last", "next", "same", "other", "another",
    # prepositions / quantifiers that capitalisation sometimes catches
    "against", "without", "between", "among", "through", "seventy", "eighty",
    "ninety", "hundred", "thousand", "million", "billion", "dozen",
    # collective roles and remaining institutional heads seen in real books
    "commune", "centre", "center", "commander", "officer", "soldier",
    "member", "leader", "delegate", "deputy", "official",
    # book titles quoted in the prose ("Proudhon's Philosophie de la Misère")
    "philosophy", "philosophie", "critique", "oeuvres", "misere", "misère",
})

# Lower-case particles that may sit between capitalised parts of a real name
# ("van der Waals", "de Gaulle", "Du Bois"). They are never evidence on their
# own, but they must not make a name fail the capitalisation test.
NAME_PARTICLES = frozenset({
    "de", "del", "della", "der", "den", "di", "da", "du", "dos", "das",
    "van", "von", "la", "le", "ten", "ter", "zu", "bin", "ibn", "al", "el",
    "af", "av",
})

# Countries, regions and camps. They are capitalised and often possessive
# ("Russia's policy"), but a possessive is not evidence of a *person*: caching
# them as "keep the Latin original" is what produced 「Russia’s」 report noise.
NON_PERSON_PLACES = frozenset({
    "russia", "germany", "france", "britain", "england", "america", "china",
    "japan", "italy", "spain", "poland", "india", "europe", "asia", "africa",
    "americas", "soviet", "ussr", "prussia", "austria", "hungary", "ireland",
    "scotland", "wales", "canada", "australia", "brazil", "mexico", "turkey",
    "greece", "rome", "athens", "sparta", "paris", "berlin", "moscow",
    "london", "vienna", "prague", "warsaw", "petersburg", "petrograd",
    "leningrad", "kiev", "ukraine", "caucasus", "siberia", "balkans",
    "european", "russian", "german", "french", "british", "american",
})

# Positive shape evidence for a *single* capitalised word. A bare surname
# without any of these (and without a canonical table entry / a title before
# it) is left alone instead of being queried and then cached as "keep Latin".
PERSON_HINT_SUFFIXES = (
    "stakhanov", "ov", "ova", "ev", "eva", "sky", "skaya", "stein", "berg",
    "mann", "son", "sen", "witz", "vich", "vitch", "dorf", "dorff", "feld",
    "baum", "hardt", "hoff", "ius", "ides", "akis", "opoulos", "escu",
    "etti", "elli", "ucci",
)

# A title or honourific immediately before the word is strong evidence.
NAME_TITLES = frozenset({
    "mr", "mrs", "ms", "dr", "prof", "professor", "saint", "st", "rev",
    "reverend", "sen", "general", "colonel", "captain", "president",
    "chancellor", "minister", "ambassador", "composer", "writer", "author",
})

# Local dictionary of collective labels: peoples, nationalities, parties,
# religious and ideological groups. These are NOT person names and must be
# answered from the dictionary before any encyclopedia is consulted:
# "Athenian" is 「雅典人」, never the city 「雅典」 that an English-Wikipedia
# redirect returns; "Republican" is 「共和党人」, not a person called Republican.
PEOPLE_LABEL_ZH = {
    # --- peoples and nationalities ---
    "athenian": "雅典人", "spartan": "斯巴达人", "corinthian": "科林斯人",
    "theban": "底比斯人", "macedonian": "马其顿人", "trojan": "特洛伊人",
    "carthaginian": "迦太基人", "syracusan": "叙拉古人", "persian": "波斯人",
    "egyptian": "埃及人", "babylonian": "巴比伦人", "assyrian": "亚述人",
    "phoenician": "腓尼基人", "byzantine": "拜占庭人", "italian": "意大利人",
    "french": "法国人", "german": "德国人", "british": "英国人",
    "english": "英国人", "scottish": "苏格兰人", "irish": "爱尔兰人",
    "american": "美国人", "canadian": "加拿大人", "australian": "澳大利亚人",
    "russian": "俄国人", "soviet": "苏联人", "polish": "波兰人",
    "austrian": "奥地利人", "hungarian": "匈牙利人", "dutch": "荷兰人",
    "belgian": "比利时人", "swiss": "瑞士人", "danish": "丹麦人",
    "swedish": "瑞典人", "norwegian": "挪威人", "portuguese": "葡萄牙人",
    "spanish": "西班牙人", "turkish": "土耳其人", "jewish": "犹太人",
    "arabian": "阿拉伯人", "indian": "印度人", "chinese": "中国人",
    "japanese": "日本人", "greek": "希腊人", "roman": "罗马人",
    "etruscan": "伊特鲁里亚人", "gallic": "高卢人", "celtic": "凯尔特人",
    "germanic": "日耳曼人", "viking": "维京人", "norman": "诺曼人",
    "anglo-saxon": "盎格鲁-撒克逊人", "ottoman": "奥斯曼人",
    "mongol": "蒙古人", "tartar": "鞑靼人", "czech": "捷克人",
    "slovak": "斯洛伐克人", "ukrainian": "乌克兰人", "romanian": "罗马尼亚人",
    "bulgarian": "保加利亚人", "serbian": "塞尔维亚人", "croatian": "克罗地亚人",
    "slovenian": "斯洛文尼亚人", "albanian": "阿尔巴尼亚人", "finnish": "芬兰人",
    "welsh": "威尔士人", "new zealander": "新西兰人", "mexican": "墨西哥人",
    "brazilian": "巴西人", "argentine": "阿根廷人", "chilean": "智利人",
    "peruvian": "秘鲁人", "colombian": "哥伦比亚人", "venezuelan": "委内瑞拉人",
    "cuban": "古巴人", "libyan": "利比亚人", "tunisian": "突尼斯人",
    "algerian": "阿尔及利亚人", "moroccan": "摩洛哥人", "sudanese": "苏丹人",
    "ethiopian": "埃塞俄比亚人", "kenyan": "肯尼亚人", "nigerian": "尼日利亚人",
    "israeli": "以色列人", "palestinian": "巴勒斯坦人", "lebanese": "黎巴嫩人",
    "syrian": "叙利亚人", "iraqi": "伊拉克人", "iranian": "伊朗人",
    "afghan": "阿富汗人", "pakistani": "巴基斯坦人", "bangladeshi": "孟加拉国人",
    "thai": "泰国人", "vietnamese": "越南人", "filipino": "菲律宾人",
    "malaysian": "马来西亚人", "indonesian": "印度尼西亚人",
    "singaporean": "新加坡人", "burmese": "缅甸人", "cambodian": "柬埔寨人",
    "mongolian": "蒙古国人",
    # --- parties, schools and political camps ---
    "republican": "共和党人", "democrat": "民主党人", "whig": "辉格党人",
    "tory": "托利党人", "liberal": "自由派", "conservative": "保守派",
    "progressive": "进步派", "radical": "激进派", "moderate": "温和派",
    "socialist": "社会主义者", "communist": "共产主义者",
    "marxist": "马克思主义者", "leninist": "列宁主义者",
    "trotskyist": "托洛茨基主义者", "stalinist": "斯大林主义者",
    "bolshevik": "布尔什维克", "menshevik": "孟什维克",
    "anarchist": "无政府主义者", "syndicalist": "工团主义者",
    "nationalist": "民族主义者", "internationalist": "国际主义者",
    "pacifist": "和平主义者", "feminist": "女权主义者",
    "fascist": "法西斯主义者", "nazi": "纳粹分子",
    "imperialist": "帝国主义者", "colonialist": "殖民主义者",
    "capitalist": "资本家", "landlord": "地主", "aristocrat": "贵族",
    "bourgeois": "资产阶级分子", "proletarian": "无产者",
    "revolutionary": "革命者", "counterrevolutionary": "反革命分子",
    "reformist": "改良主义者", "revisionist": "修正主义者",
    "dogmatist": "教条主义者", "opportunist": "机会主义者",
    "loyalist": "保皇派", "royalist": "保皇党人", "separatist": "分离主义者",
    "expansionist": "扩张主义者", "isolationist": "孤立主义者",
    # --- religious groups ---
    "christian": "基督徒", "catholic": "天主教徒", "protestant": "新教徒",
    "orthodox": "东正教徒", "muslim": "穆斯林", "islamist": "伊斯兰主义者",
    "buddhist": "佛教徒", "hindu": "印度教徒", "confucian": "儒家学者",
    "atheist": "无神论者", "agnostic": "不可知论者", "puritan": "清教徒",
    "quaker": "贵格会教徒", "methodist": "卫理公会教徒",
    "baptist": "浸信会教徒", "presbyterian": "长老会教徒",
}

# Napoleon's / Napoleon’s / Marx' are the same person as Napoleon / Marx.
POSSESSIVE_RE = re.compile(r"(?:['’]s|['’])\s*$", re.I)
WEB_STOPWORDS = {
    "维基百科", "中文", "译名", "搜索", "人名", "百科", "词条", "结果", "网页",
    "百度", "必应", "翻译", "词典", "资料", "相关", "更多", "查看", "快照",
    "中文名", "英文名", "姓名", "人物", "简介", "页面", "知乎", "博客",
    # Search-engine chrome (traditional Chinese variants included). A results
    # page echoes the query next to these words; they are never a rendering.
    "搜尋", "搜尋結果", "找不到", "沒有", "結果", "設定", "登入", "首頁",
    "下一頁", "上一頁", "版權", "隱私", "條款", "廣告", "贊助", "繁體",
    "繁体", "简体", "全部", "圖片", "影片", "新聞", "地圖", "學術",
    "關鍵字", "關鍵詞", "抱歉", "載入", "請輸入", "跳至", "跳到", "所有",
}

STATUS_LOCKED = "locked"
STATUS_SUGGESTED = "suggested"
STATUS_KEEP = "keep_original"

# A lookup phase must never become the reason a translation feels slow. The
# whole phase is time-boxed; anything still pending when the budget expires is
# cached as "keep the original" instead of being retried on the next run.
MIN_PHASE_SEC = 3.0
MAX_PHASE_WORKERS = 12
MAX_PENDING = 240

# Only used by the *audit* to flag the classic "translated into a different
# famous person" failure. This is a heuristic hint, never a translation rule,
# and it never changes the proposition in the source text.
KNOWN_FIGURES = (
    ("stalin", "斯大林"), ("lenin", "列宁"), ("marx", "马克思"),
    ("engels", "恩格斯"), ("trotsky", "托洛茨基"), ("khrushchev", "赫鲁晓夫"),
    ("gorbachev", "戈尔巴乔夫"), ("hitler", "希特勒"), ("churchill", "丘吉尔"),
    ("hegel", "黑格尔"), ("heidegger", "海德格尔"), ("kant", "康德"),
    ("nietzsche", "尼采"), ("keynes", "凯恩斯"), ("ricardo", "李嘉图"),
)

# Established Simplified-Chinese renderings for figures in the workbench's
# target domain (economics, history, political economy, classic theory).
# This table is checked BEFORE Wikipedia: a langlink may point at a regional
# variant (e.g. "Ricardo" -> 「列卡度」) or at a disambiguation page. A name
# present here never causes a network request; a name absent here goes on to
# Wikipedia / Wikidata / general search, and only then to "keep the original".
# A human edit in names.json always wins over this table.
CANONICAL_ZH = {
    "stakhanov": "斯达汉诺夫", "alexei stakhanov": "阿列克谢·斯达汉诺夫",
    "marx": "马克思", "karl marx": "卡尔·马克思",
    "engels": "恩格斯", "friedrich engels": "弗里德里希·恩格斯",
    "lenin": "列宁", "stalin": "斯大林", "trotsky": "托洛茨基",
    "hegel": "黑格尔", "kant": "康德", "nietzsche": "尼采",
    "heidegger": "海德格尔", "ricardo": "李嘉图", "david ricardo": "大卫·李嘉图",
    "adam smith": "亚当·斯密", "smith": "史密斯", "keynes": "凯恩斯",
    "proudhon": "蒲鲁东", "bakunin": "巴枯宁", "luxemburg": "卢森堡",
    "rousseau": "卢梭", "montesquieu": "孟德斯鸠", "voltaire": "伏尔泰",
    "plato": "柏拉图", "aristotle": "亚里士多德", "descartes": "笛卡尔",
    "spinoza": "斯宾诺莎", "locke": "洛克", "hume": "休谟",
    "weber": "韦伯", "durkheim": "涂尔干", "sismondi": "西斯蒙第",
    "quesnay": "魁奈", "malthus": "马尔萨斯", "mill": "穆勒",
    # --- economics ---
    "marshall": "马歇尔", "walras": "瓦尔拉斯", "pareto": "帕累托",
    "schumpeter": "熊彼特", "hayek": "哈耶克", "friedman": "弗里德曼",
    "galbraith": "加尔布雷思", "veblen": "凡勃伦", "commons": "康芒斯",
    "mitchell": "米切尔", "kuznets": "库兹涅茨", "hicks": "希克斯",
    "samuelson": "萨缪尔森", "solow": "索洛", "robinson": "罗宾逊",
    "chamberlin": "张伯伦", "kalecki": "卡莱茨基", "sraffa": "斯拉法",
    "harrod": "哈罗德", "domar": "多马", "piketty": "皮凯蒂",
    "braudel": "布罗代尔", "wallerstein": "沃勒斯坦", "polanyi": "波兰尼",
    "coase": "科斯", "acemoglu": "阿西莫格鲁",
    # --- philosophy ---
    "fichte": "费希特", "schelling": "谢林", "schopenhauer": "叔本华",
    "wittgenstein": "维特根斯坦", "frege": "弗雷格", "husserl": "胡塞尔",
    "merleau-ponty": "梅洛-庞蒂", "sartre": "萨特", "camus": "加缪",
    "derrida": "德里达", "foucault": "福柯", "deleuze": "德勒兹",
    "adorno": "阿多诺", "habermas": "哈贝马斯", "benjamin": "本雅明",
    "gramsci": "葛兰西", "lukacs": "卢卡奇", "korsch": "科尔施",
    "althusser": "阿尔都塞", "levi-strauss": "列维-斯特劳斯",
    "barthes": "巴特", "blanchot": "布朗肖", "agamben": "阿甘本",
    "badiou": "巴迪欧", "ranciere": "朗西埃", "zizek": "齐泽克",
    "lacan": "拉康", "girard": "吉拉尔", "lyotard": "利奥塔",
    "baudrillard": "鲍德里亚", "socrates": "苏格拉底", "homer": "荷马",
    "thucydides": "修昔底德", "herodotus": "希罗多德", "polybius": "波利比乌斯",
    "cicero": "西塞罗", "caesar": "凯撒", "augustine": "奥古斯丁",
    "aquinas": "阿奎那", "plotinus": "普罗提诺", "diogenes": "第欧根尼",
    "epicurus": "伊壁鸠鲁", "seneca": "塞涅卡", "livy": "李维",
    # --- history and political thought ---
    "tocqueville": "托克维尔", "burckhardt": "布克哈特",
    "hobsbawm": "霍布斯鲍姆", "bloch": "布洛赫", "elias": "埃利亚斯",
    "collingwood": "柯林武德", "acton": "阿克顿", "ranke": "兰克",
    "mommsen": "蒙森", "gibbon": "吉本", "guizot": "基佐",
    "michelet": "米什莱", "marat": "马拉", "robespierre": "罗伯斯庇尔",
    "danton": "丹东", "blanqui": "布朗基", "fourier": "傅立叶",
    "saint-simon": "圣西门", "comte": "孔德", "louis blanc": "路易·勃朗",
    # --- workers' movements ---
    "kautsky": "考茨基", "bernstein": "伯恩施坦",
    "plekhanov": "普列汉诺夫", "bukharin": "布哈林",
    "zinoviev": "季诺维也夫", "kamenev": "加米涅夫", "molotov": "莫洛托夫",
    "brezhnev": "勃列日涅夫", "andropov": "安德罗波夫",
    "che guevara": "切·格瓦拉", "castro": "卡斯特罗",
}


KNOWN_LATIN = frozenset(fig for fig, _zh in KNOWN_FIGURES)


def strip_possessive(name: str) -> str:
    """Dictionary form of a possibly possessive Latin name.

    ``Napoleon's`` / ``Napoleon’s`` / ``Marx'`` all look up as ``Napoleon`` /
    ``Marx``. The cached key is the dictionary form, so one lookup serves every
    inflection in the book.
    """
    text = (name or "").strip()
    return POSSESSIVE_RE.sub("", text).strip(" \t-'’")


def canonical_rendering(name: str, target_lang: str = "zh-Hans") -> str:
    """Local dictionary / standard rendering, or empty when unknown.

    The group-label dictionary comes first: "Athenian" is 「雅典人」 and
    "Republican" is 「共和党人」, never the place or a person that Wikipedia
    might redirect to. Both tables resolve locally before any network call.

    Contract v3 §3.6: both tables are *Chinese* transliteration tables, so
    they are skipped entirely for a non-Chinese target language -- otherwise a
    French/German/Japanese project would be handed Chinese renderings.
    """
    if not languages.is_chinese_variant(target_lang):
        return ""
    key = re.sub(r"\s+", " ", strip_possessive(name).lower())
    return PEOPLE_LABEL_ZH.get(key, "") or CANONICAL_ZH.get(key, "")


def _plural_common_noun(word: str) -> bool:
    """True for plural group/topic nouns ("Socialists", "Armies", "Officers").

    Surnames that merely end in -s (Jones, Adams, Keynes) are left alone: the
    stem must itself be a known ordinary word or a group-label ending.
    """
    low = strip_possessive(word).lower()
    if not low.endswith("s") or low.endswith("ss") or len(low) < 5:
        return False
    stems = []
    if low.endswith("ies"):
        stems.append(low[:-3] + "y")
    if low.endswith("es"):
        stems.append(low[:-2])
    stems.append(low[:-1])
    for stem in stems:
        if stem in NON_PERSON_PHRASE_WORDS or stem in NON_PERSON:
            return True
        if stem in PEOPLE_LABEL_ZH or low in PEOPLE_LABEL_ZH:
            return True
        if stem.endswith(("ist", "ian", "ite", "ine", "ese")):
            return True
    return False


def _phrase_is_not_person(words: list[str]) -> bool:
    """Reject capitalised *phrases* that name a topic rather than a person.

    Only applies to multi-word candidates; a single word keeps the existing
    evidence-based gate. The first word being a demonym is decisive
    ("German Philistines" is a group, "Fourier" is a person).
    """
    if len(words) < 2:
        return False
    lows = [strip_possessive(w).lower() for w in words]
    if lows[0] in PEOPLE_LABEL_ZH:
        return True
    for low in lows:
        if low in NAME_PARTICLES:
            continue
        if low in NON_PERSON_PHRASE_WORDS or low in NON_PERSON:
            return True
        if _plural_common_noun(low):
            return True
    return False


def _is_person_candidate(name: str, before: str = "", after: str = "",
                         known_people: set[str] | None = None,
                         stop: set[str] | None = None,
                         possessive: bool = False) -> bool:
    """Precision-first gate. Capitalisation alone is never sufficient evidence.

    A candidate must clear three hurdles: it is not an ordinary word, its
    shape is compatible with a surname, and a *single* word must additionally
    have positive evidence (canonical table, characteristic suffix, honorific
    or a life-date). Multi-word ``First Last`` sequences and people already
    seen in this book under a full name are accepted directly.
    """
    name = strip_possessive(name)
    if len(name) < 4:
        return False
    low = name.lower()
    words = [w for w in re.split(r"[\s\-]+", name) if w]
    if not words or len(words) > 3:
        return False
    blocked = set(NON_PERSON)
    if stop:
        blocked |= {str(w).lower() for w in stop}
    known = {str(w).lower() for w in (known_people or set())}
    if low in blocked:
        return False
    if low in known:
        return True
    # A single capitalised abstract/institutional noun ("Reason", "Reform")
    # is prose, not a person: no lookup, no "keep the Latin original" row.
    if low in NON_PERSON_PHRASE_WORDS:
        return False
    if any(w.lower() in blocked for w in words):
        return False
    if any(w.isupper() and len(w) > 1 for w in words):
        return False  # acronyms such as GDP / USA are not people
    # Locally resolved names need no network evidence and no surname shape.
    if low in PEOPLE_LABEL_ZH or low in CANONICAL_ZH or low in KNOWN_LATIN:
        return True
    lows = [strip_possessive(w).lower() for w in words]
    if low in NON_PERSON_PLACES or any(w in NON_PERSON_PLACES for w in lows):
        return False
    # "Accordingly", "Condition", "Historical", "Capitalism" ... are not names.
    if any(any(w.lower().endswith(suf) for suf in NON_NAME_SUFFIXES)
           for w in words):
        return False
    # An explicit possessive on a capitalised word is itself strong evidence:
    # "Napoleon's" is somebody, "According's" is not English. The suffix was
    # already stripped above and the dictionary form is what gets cached.
    if possessive:
        return True
    # The normal Western ``FirstLast`` / ``First Middle Last`` shape. Every
    # part must be capitalised (particles excepted) and the phrase must not be
    # a topic: "Hard-won" is not "Hard Won", "Prison Reform" is not a person.
    if len(words) >= 2:
        for word in words:
            if word.lower() in NAME_PARTICLES:
                continue
            if not word[:1].isupper():
                return False
        if _phrase_is_not_person(words):
            return False
        return True
    # Single word from here on: demand a positive signal before any lookup.
    if any(low.endswith(suf) for suf in PERSON_HINT_SUFFIXES):
        return True
    prev = re.findall(r"[A-Za-zÀ-ÿ]+", before or "")
    if prev and prev[-1].lower() in NAME_TITLES:
        return True
    if re.search(r"\b(?:1[5-9]|20)\d{2}\s*[-–—]\s*(?:\d{2,4})?", after or ""):
        return True
    return False


def shape_rendering(name: str, zh: str) -> str:
    """Keep the same granularity as the source.

    A bare surname such as "Hegel" must not gain a given name that is absent
    from the source text; 「格奥尔格·…·黑格尔」 becomes 「黑格尔」.
    """
    if not zh:
        return ""
    if "·" not in zh:
        return zh
    if len(re.split(r"[\s\-]+", (name or "").strip())) > 1:
        return zh
    parts = [p for p in re.split(r"[·•・]", zh) if p]
    shaped = parts[-1] if len(parts) >= 2 else zh
    return shaped if CJK_NAME_RE.fullmatch(shaped) else zh


def _is_definitely_not_person(name: str, stop: set[str] | None = None) -> bool:
    """Clear-cut ordinary words only, for healing caches from older builds.

    Deliberately weaker than :func:`_is_person_candidate`: a real surname that
    simply could not be resolved must stay cached, otherwise every run would
    query it again and again. Only words that cannot be a person by shape or
    dictionary membership are dropped.
    """
    name = strip_possessive(name)
    low = name.lower()
    words = [w for w in re.split(r"[\s\-]+", name) if w]
    if not words:
        return True
    blocked = set(NON_PERSON) | {str(w).lower() for w in (stop or ())}
    lows = [strip_possessive(w).lower() for w in words]
    if low in blocked or any(w in blocked for w in lows):
        return True
    if low in NON_PERSON_PHRASE_WORDS or low in NON_PERSON_PLACES:
        return True
    if any(w in NON_PERSON_PLACES for w in lows):
        return True
    if _plural_common_noun(low):
        return True
    if any(w.isupper() and len(w) > 1 for w in words):
        return True
    if any(any(w.endswith(s) for s in NON_NAME_SUFFIXES) for w in lows):
        return True
    # Mixed capitalisation ("Hard-won") and topic phrases ("Prison Reform",
    # "Human Nature") are prose cached as names by older builds.
    if any(w.lower() not in NAME_PARTICLES and not w[:1].isupper()
           for w in words):
        return True
    if _phrase_is_not_person(words):
        return True
    return False


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _load(book_id: str) -> dict[str, Any]:
    data = store.read_json(store.p_names(book_id), {})
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return {"version": 1, "items": {}, "updated_at": ""}
    return data


def public(book_id: str) -> dict[str, Any]:
    data = _load(book_id)
    rows = []
    for key, item in sorted(data["items"].items(), key=lambda kv: kv[0].lower()):
        if not isinstance(item, dict):
            continue
        rows.append({
            "source": key,
            "target": str(item.get("target", "") or ""),
            "status": str(item.get("status", STATUS_KEEP)),
            "origin": str(item.get("origin", "none")),
            "evidence": str(item.get("evidence", "") or ""),
            "confidence": str(item.get("confidence", "") or ""),
            "query_sec": float(item.get("query_sec", 0) or 0),
            "first_unit_id": str(item.get("first_unit_id", "") or ""),
            "at": str(item.get("at", "") or ""),
        })
    return {
        "items": rows,
        "total": len(rows),
        "locked": sum(1 for r in rows if r["status"] == STATUS_LOCKED and r["target"]),
        "suggested": sum(1 for r in rows if r["status"] == STATUS_SUGGESTED),
        "keep_original": sum(1 for r in rows if r["status"] == STATUS_KEEP),
        "updated_at": data.get("updated_at", ""),
    }


def set_items(book_id: str, edits: list[dict[str, Any]], refresh: bool = False) -> dict[str, Any]:
    """Human overrides win over any network result; empty target keeps original."""
    data = _load(book_id)
    items = data["items"]
    for edit in edits:
        key = str(edit.get("source", "") or "").strip()
        if not key:
            continue
        if refresh:
            items.pop(key, None)
            continue
        target = str(edit.get("target", "") or "").strip()
        status = str(edit.get("status", "") or "")
        if status not in (STATUS_LOCKED, STATUS_SUGGESTED, STATUS_KEEP):
            status = STATUS_LOCKED if target else STATUS_KEEP
        if not target:
            status = STATUS_KEEP
        old = items.get(key, {}) if isinstance(items.get(key), dict) else {}
        items[key] = {
            **old,
            "source": key, "target": target, "status": status,
            "origin": "human",
            "confidence": "high" if target else "none",
            "evidence": "人工决定（覆盖任何联网结果）" if target else "人工决定保留拉丁原名",
            "at": _now(),
        }
    data["updated_at"] = _now()
    store.save_json(store.p_names(book_id), data)
    return public(book_id)


def resolved(book_id: str) -> dict[str, dict[str, Any]]:
    """All cached person-name rows, including renderings resolved earlier."""
    items = _load(book_id).get("items") or {}
    return {str(k): v for k, v in items.items() if isinstance(v, dict)}


def extract_candidates(text: str, lang: str = "en",
                       known_terms: set[str] | None = None,
                       known_people: set[str] | None = None) -> list[str]:
    """Latin proper-name candidates. Precision matters more than recall here.

    Every false positive costs a network round trip *and* writes a misleading
    "keep this Latin word" hint into the prompt, so a capital letter is only
    the first of several checks (see :func:`_is_person_candidate`).
    """
    known = {str(x).lower() for x in (known_terms or set())}
    stop = {w.lower() for w in languages.stopwords(lang)} | NON_PERSON
    out: list[str] = []
    source = text or ""
    for m in LATIN_NAME_RE.finditer(source):
        name = strip_possessive(m.group(1))
        if name.lower() in known:
            continue
        before = source[max(0, m.start() - 80):m.start()]
        after = source[m.end():m.end() + 80]
        possessive = bool(POSSESSIVE_RE.search(m.group(1)))
        if not _is_person_candidate(name, before, after, known_people, stop,
                                    possessive):
            # A regex match such as "The Athenian" glues a determiner to a
            # demonym. The phrase is not a name, but the word itself has a
            # standard rendering the model must be told about.
            for word in re.split(r"[\s\-]+", name):
                if len(word) < 4 or not word[0].isupper():
                    continue
                if _is_person_candidate(word, before, after, known_people, stop,
                                        bool(POSSESSIVE_RE.search(word))):
                    if word not in out:
                        out.append(word)
            continue
        if name not in out:
            out.append(name)
    return out[:24]


def person_aliases(candidates: list[str]) -> set[str]:
    """Surnames learned from full names, so a later bare ``Cliff`` is found.

    ``Tony Cliff`` is a strong person signal; the same book later calling him
    simply ``Cliff`` should reuse that cached rendering rather than dropping
    the name because a lone word has no positive evidence of its own.
    """
    out: set[str] = set()
    for item in candidates or []:
        parts = [w for w in re.split(r"[\s\-]+", strip_possessive(item)) if w]
        if len(parts) >= 2:
            out.add(parts[-1].lower())
    return out


def _clean_zh(title: str, target_lang: str = "zh-Hans") -> str:
    """Normalise a wiki title into a rendering for ``target_lang``.

    Contract v3 §3.6: the Han-only shape check is a *Chinese* rule. For a
    non-Chinese target (fr/de/ja/ko/custom BCP-47) a Han-only regex would
    reject every legitimate result, so the check is skipped and only the
    length/emptiness guard remains.
    """
    t = html.unescape(str(title or ""))
    t = re.split(r"[（(]", t)[0].strip()
    t = re.sub(r"\s+", "", t)
    t = t.strip("·-—,，。")
    if not t or not (2 <= len(t) <= 20):
        return ""
    if languages.is_chinese_variant(target_lang) and not CJK_NAME_RE.fullmatch(t):
        return ""
    return t


def _get_json(client: httpx.Client, url: str, params: dict[str, Any],
              timeout: float) -> dict[str, Any] | None:
    r = client.get(url, params=params, timeout=timeout)
    if r.status_code != 200:
        return None
    value = r.json()
    return value if isinstance(value, dict) else None


def _enwiki_langlink(client: httpx.Client, title: str, timeout: float,
                     target_lang: str = "zh-Hans") -> tuple[str, str] | None:
    # Contract v3 §3.6: the langlink edition follows the project's target
    # language instead of the hardcoded Chinese one.
    wiki_code = languages.target_profile(target_lang)["wiki_code"]
    data = _get_json(client, ENWIKI, {
        "action": "query", "titles": title, "prop": "langlinks",
        "lllang": wiki_code, "redirects": 1, "format": "json",
    }, timeout)
    if not data:
        return None
    for page in (data.get("query", {}).get("pages", {}) or {}).values():
        for link in (page.get("langlinks") or []):
            zh = _clean_zh(link.get("*", ""), target_lang)
            if zh:
                return zh, str(link.get("*", ""))
    return None


def _try_enwiki(client: httpx.Client, name: str, timeout: float,
                target_lang: str = "zh-Hans") -> tuple[str, str, str] | None:
    hit = _enwiki_langlink(client, name, timeout, target_lang)
    if hit:
        return hit[0], STATUS_LOCKED, f"英文维基跨语言链接 → {hit[1]}"
    # Exact-title lookup misses common variants ("Leon Trotsky" vs "Trotsky").
    # Search English Wikipedia first, then use that page's Chinese langlink.
    data = _get_json(client, ENWIKI, {
        "action": "query", "list": "search", "srsearch": name,
        "srlimit": 4, "srprop": "titlesnippet", "format": "json",
    }, timeout)
    if not data:
        return None
    surname = name.split()[-1].lower()
    for result in (data.get("query", {}).get("search") or [])[:4]:
        title = str(result.get("title", "") or "")
        if not title:
            continue
        low = title.lower()
        if name.lower() not in low and surname not in low:
            continue
        hit = _enwiki_langlink(client, title, timeout, target_lang)
        if hit:
            return hit[0], STATUS_LOCKED, f"英文维基搜索「{title}」跨语言链接 → {hit[1]}"
    return None


def _try_wikidata(client: httpx.Client, name: str, timeout: float) -> tuple[str, str, str] | None:
    data = _get_json(client, WIKIDATA, {
        "action": "wbsearchentities", "search": name, "language": "zh",
        "uselang": "zh", "type": "item", "limit": 4, "format": "json",
    }, timeout)
    if not data:
        return None
    surname = name.split()[-1].lower()
    for ent in data.get("search", [])[:4]:
        zh = _clean_zh(ent.get("label", ""))
        if not zh:
            continue
        # Wikidata entity search is fuzzy. Require an English/Latin match before
        # trusting a Chinese label, otherwise we could attach the wrong person's
        # name -- the exact failure this module exists to prevent.
        match = ent.get("match") or {}
        evidence = f"{match.get('text', '')} {ent.get('description', '')}".lower()
        if surname not in evidence and name.lower() not in evidence:
            continue
        return zh, STATUS_LOCKED, f"Wikidata {ent.get('id', '')} 中文标签 → {ent.get('label', '')}"
    return None


def _try_zhwiki(client: httpx.Client, name: str, timeout: float) -> tuple[str, str, str] | None:
    data = _get_json(client, ZHWIKI, {
        "action": "query", "list": "search", "srsearch": name,
        "srlimit": 3, "srprop": "snippet|titlesnippet", "format": "json",
    }, timeout)
    if not data:
        return None
    surname = (name or "").split()[-1]
    for hit in (data.get("query", {}).get("search") or [])[:3]:
        zh = _clean_zh(hit.get("title", ""))
        if not zh:
            continue
        snippet = SPACE_RE.sub(" ", TAG_RE.sub(" ",
            str(hit.get("snippet", "") or hit.get("titlesnippet", ""))))
        # A bare Chinese search hit is NOT evidence that it renders the Latin
        # name: "Study Guides" once resolved to 吐尔尕特山口 (a mountain pass),
        # which was then injected into the prompt as a locked "translation".
        # Require the Latin name/surname in the snippet, or the unmistakable
        # transliteration shape with a middle dot. False negatives simply keep
        # the original spelling, which is the safe failure mode.
        linked = (re.search(re.escape(name), snippet, re.I)
                  or (surname and re.search(re.escape(surname), snippet, re.I)))
        if not linked and "·" not in zh:
            continue
        return zh, STATUS_LOCKED, f"中文维基条目 → {hit.get('title', '')}"
    return None


def _try_web(client: httpx.Client, name: str, timeout: float) -> tuple[str, str, str] | None:
    """Very conservative fallback: only an explicit rendering construction.

    A search-results page echoes the query right next to its own UI labels, so
    "any Chinese word within 90 characters of the Latin surname" is NOT
    evidence of a translation -- it once turned the nonsense name "Zzzqqxx"
    into the Traditional Chinese UI word "搜尋". Require the Latin name and the
    Chinese candidate to be joined by a parenthetical rendering instead.
    """
    key = (name or "").strip()
    if not key:
        return None
    surname = key.split()[-1]
    zh = "[" + CJK + r"·]{2,12}"
    patterns = (
        # "Adam Smith（亚当·斯密）" / "Adam Smith (亚当·斯密)"
        re.compile(re.escape(key) + r"\s*[（(]\s*(?P<zh>" + zh + r")\s*[)）]", re.I),
        # "亚当·斯密（Smith）" / "亚当·斯密 (Adam Smith)"
        re.compile(r"(?P<zh>" + zh + r")\s*[（(]\s*(?:"
                   + re.escape(key) + "|" + re.escape(surname) + r")\s*[)）]", re.I),
    )
    for label, url, param in WEB_SEARCHES:
        try:
            r = client.get(url, params={param: f"{name} 中文译名"},
                           timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code != 200:
                continue
            text = SPACE_RE.sub(" ", TAG_RE.sub(" ", r.text or ""))
            for pat in patterns:
                for m in pat.finditer(text):
                    cand = m.group("zh").strip("·")
                    if not (2 <= len(cand) <= 12):
                        continue
                    if cand in WEB_STOPWORDS or any(w in cand for w in WEB_STOPWORDS):
                        continue
                    near = text[max(0, m.start() - 30):m.end() + 30]
                    if key.lower() not in near.lower() and surname.lower() not in near.lower():
                        continue
                    return cand, STATUS_SUGGESTED, f"{label} 搜索片段 → {near[:160]}"
        except Exception:
            continue
    return None


def probe_wiki(timeout: float = 1.5) -> bool:
    """One cheap reachability check per run, so unreachable Wikipedia hosts do
    not get hammered once per candidate name."""
    try:
        with httpx.Client(trust_env=True, follow_redirects=True,
                          timeout=timeout,
                          headers={"User-Agent": WIKI_UA}) as client:
            r = client.get(ENWIKI, params={"action": "query", "meta": "siteinfo",
                                           "format": "json"}, timeout=timeout)
            return r.status_code == 200
    except Exception:
        return False


def lookup(name: str, settings: Any, timeout: float = 4.0,
           wiki_ok: bool = True, target_lang: str = "zh-Hans") -> dict[str, Any]:
    """Never raises; every failure degrades to 'keep the original spelling'."""
    started = time.monotonic()
    out: dict[str, Any] = {
        "source": name, "target": "", "status": STATUS_KEEP,
        "origin": "none", "evidence": "", "confidence": "",
        "query_sec": 0.0, "attempts": 0, "at": _now(),
    }
    if not bool(getattr(settings, "names_lookup", False)):
        out["origin"] = "disabled"
        return out
    # A reliable local rendering beats any network round trip: it is both
    # faster and immune to Wikipedia redirecting "Athenian" to the city
    # "Athens". This path sends nothing off the machine.
    local = canonical_rendering(name, target_lang)
    if local:
        out.update({
            "target": local, "status": STATUS_LOCKED, "origin": "canonical",
            "evidence": "本机词典／标准译名（优先于百科，无需联网）",
            "confidence": "high", "query_sec": round(time.monotonic() - started, 3),
        })
        return out
    web_fallback = bool(getattr(settings, "names_web_fallback", False))
    if not wiki_ok and not web_fallback:
        out["query_sec"] = round(time.monotonic() - started, 3)
        return _finalize(out, name, target_lang)
    deadline = started + max(2.0, timeout) * 2.0
    attempts = 0
    try:
        with httpx.Client(trust_env=True, follow_redirects=True,
                          timeout=timeout,
                          headers={"User-Agent": WIKI_UA}) as client:
            if wiki_ok:
                checks = (
                    ("enwiki", _try_enwiki),
                    ("wikidata", _try_wikidata),
                    ("zhwiki", _try_zhwiki),
                )
                for origin, fn in checks:
                    if time.monotonic() >= deadline:
                        break
                    attempts += 1
                    try:
                        if fn is _try_enwiki:
                            hit = fn(client, name, timeout, target_lang)
                        else:
                            hit = fn(client, name, timeout)
                    except Exception:
                        hit = None
                    if hit:
                        zh, status, evidence = hit
                        out.update({"target": zh, "status": status, "origin": origin,
                                    "evidence": evidence, "confidence": "high"})
                        break
            if not out["target"] and web_fallback:
                if time.monotonic() < deadline:
                    attempts += 1
                    try:
                        hit = _try_web(client, name, timeout)
                    except Exception:
                        hit = None
                    if hit:
                        zh, status, evidence = hit
                        out.update({"target": zh, "status": status, "origin": "web",
                                    "evidence": evidence, "confidence": "low"})
    except Exception:
        out["origin"] = "error"
    out["attempts"] = attempts
    out["query_sec"] = round(time.monotonic() - started, 3)
    return _finalize(out, name, target_lang)


def _finalize(out: dict[str, Any], name: str,
              target_lang: str = "zh-Hans") -> dict[str, Any]:
    """Normalise granularity and regional variants, then apply the safe default."""
    if out.get("target"):
        shaped = shape_rendering(name, str(out["target"]))
        if shaped != out["target"]:
            out["evidence"] = (str(out.get("evidence", "") or "")
                               + f"；原文只写了姓，按粒度取「{shaped}」").strip("；")
            out["target"] = shaped
    canonical = canonical_rendering(name, target_lang)
    if canonical and canonical != out.get("target"):
        if out.get("target"):
            out["evidence"] = (str(out.get("evidence", "") or "")
                               + f"；联网给出「{out['target']}」，按简体中文通行译法采用「{canonical}」").strip("；")
        else:
            out["origin"] = "canonical"
            out["evidence"] = "本机标准译名表（优先于百科，无需联网）"
        out["target"] = canonical
        out["status"] = STATUS_LOCKED
        out["confidence"] = "high"
    if not out.get("target"):
        out["status"] = STATUS_KEEP
        out["confidence"] = "none"
        if out["origin"] in ("none", ""):
            out["origin"] = "not_found"
    return out


def _fallback_row(name: str, uid: str, origin: str,
                  target_lang: str = "zh-Hans") -> dict[str, Any]:
    row = {
        "source": name, "target": "", "status": STATUS_KEEP,
        "origin": origin, "evidence": "", "confidence": "none",
        "query_sec": 0.0, "attempts": 0, "first_unit_id": uid, "at": _now(),
    }
    # Even with lookup disabled / on timeout, a locally known demonym must not
    # be turned into a "keep Latin original" instruction for the translator.
    local = canonical_rendering(name)
    if local:
        row.update({"target": local, "status": STATUS_LOCKED,
                    "origin": "canonical", "confidence": "high",
                    "evidence": "本机词典／标准译名（无需联网）"})
    return row


def prepare(book_id: str, ms: Any, units: list[Any], settings: Any,
            known_terms: set[str] | None = None,
            timeout: float = 4.0, retry: bool = False,
            budget_sec: float | None = None) -> tuple[dict[str, str], dict[str, Any]]:
    """Look up first-appearance names for *these* units only, once, in parallel.

    The phase has a hard wall-clock budget. Names that cannot be resolved inside
    it are cached as "keep the original" so a later run never repeats the wait.
    """
    started = time.monotonic()
    data = _load(book_id)
    items = data["items"]
    if retry:
        # Explicit "scan names" should retry earlier timeouts / not-queried
        # rows; translation itself never discards a human decision.
        for key, row in list(items.items()):
            if (isinstance(row, dict) and row.get("origin") != "human"
                    and not str(row.get("target", "") or "").strip()):
                items.pop(key, None)
    lang = ms.source_language
    known = {str(x).lower() for x in (known_terms or set())}
    lang_stop = {w.lower() for w in languages.stopwords(lang)}

    # Heal caches produced by the earlier capitalisation-only detector:
    # ordinary words such as "According" must not survive as "keep Latin".
    pruned = corrected = 0
    for key in list(items):
        row = items.get(key)
        if not isinstance(row, dict) or row.get("origin") == "human":
            continue
        if _is_definitely_not_person(key, lang_stop):
            items.pop(key, None)
            pruned += 1
            continue
        local = canonical_rendering(key)
        if local and local != row.get("target"):
            row.update({"target": local, "status": STATUS_LOCKED,
                        "origin": "canonical", "confidence": "high",
                        "evidence": "本机词典／标准译名（已纠正旧缓存）"})
            corrected += 1

    # Pass 1 collects full names; pass 2 lets their surnames count as known
    # people so a later bare "Cliff" reuses the "Tony Cliff" decision.
    first = [extract_candidates(u.source_plain(), lang, known) for u in units]
    aliases: set[str] = set()
    for cands in first:
        aliases |= person_aliases(cands)
    for key, row in items.items():
        if isinstance(row, dict) and row.get("target") and row.get("origin") != "human":
            aliases |= person_aliases([key])
    per_unit: dict[str, list[str]] = {}
    pending: dict[str, str] = {}
    for u, _pre in zip(units, first):
        cands = extract_candidates(u.source_plain(), lang, known, aliases)
        per_unit[u.unit_id] = cands
        for c in cands:
            if c not in items and c not in pending:
                pending[c] = u.unit_id
    names = list(pending)[:MAX_PENDING]
    enabled = bool(getattr(settings, "names_lookup", False))
    budget = (max(MIN_PHASE_SEC, float(budget_sec))
              if budget_sec else max(MIN_PHASE_SEC, min(30.0, float(timeout or 4.0) * 5.0)))
    stats: dict[str, Any] = {
        "candidates": len(pending), "queried": 0, "found": 0,
        "keep_original": 0, "web_fallback_hits": 0, "errors": 0,
        "timed_out": 0, "budget_sec": round(budget, 2),
        "wiki_available": None, "web_fallback": bool(getattr(settings, "names_web_fallback", False)),
        "sec": 0.0, "enabled": enabled,
        "pruned_non_persons": pruned, "canonical_corrections": corrected,
    }
    if not pending:
        # Nothing new to look up, but cached renderings (including healing
        # from the previous branch) still have to reach the prompt.
        data["updated_at"] = _now()
        store.save_json(store.p_names(book_id), data)
        hints: dict[str, str] = {}
        for uid, cands in per_unit.items():
            rows = [items[c] for c in cands if c in items and isinstance(items[c], dict)]
            if rows:
                hints[uid] = hints_text(rows)
        stats["sec"] = round(time.monotonic() - started, 3)
        return hints, stats

    if enabled:
        wiki_ok = probe_wiki(min(1.5, max(0.6, timeout / 2)))
        stats["wiki_available"] = wiki_ok
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=MAX_PHASE_WORKERS)
        futures = {pool.submit(lookup, name, settings, timeout, wiki_ok): name
                   for name in names}
        # shutdown(wait=False) is deliberate: a with-block would block until
        # every slow request finishes and silently defeat the budget.
        done, not_done = concurrent.futures.wait(
            futures, timeout=max(0.5, budget - (time.monotonic() - started)))
        for future in done:
            name = futures[future]
            try:
                row = future.result()
            except Exception:
                row = _fallback_row(name, pending[name], "error")
            row["first_unit_id"] = pending[name]
            items[name] = row
            stats["queried"] += 1
            if row.get("target") and row.get("status") != STATUS_KEEP:
                stats["found"] += 1
                if row.get("origin") == "web":
                    stats["web_fallback_hits"] += 1
            else:
                stats["keep_original"] += 1
            if row.get("origin") in ("error", "not_found"):
                stats["errors"] += 1
        for future in not_done:
            future.cancel()
            name = futures[future]
            items[name] = _fallback_row(name, pending[name], "phase_timeout")
            stats["keep_original"] += 1
            stats["timed_out"] += 1
        pool.shutdown(wait=False, cancel_futures=True)
        # Everything not submitted (beyond MAX_PENDING) also gets a stable row.
        for name, uid in pending.items():
            if name not in items:
                items[name] = _fallback_row(name, uid, "not_queried")
                stats["keep_original"] += 1
    else:
        origin = "disabled" if not enabled else "mock"
        for name, uid in pending.items():
            items[name] = _fallback_row(name, uid, origin)
            stats["keep_original"] += 1

    data["updated_at"] = _now()
    store.save_json(store.p_names(book_id), data)

    hints: dict[str, str] = {}
    for uid, cands in per_unit.items():
        rows = [items[c] for c in cands if c in items and isinstance(items[c], dict)]
        if rows:
            hints[uid] = hints_text(rows)
    stats["sec"] = round(time.monotonic() - started, 3)
    return hints, stats


def scan(book_id: str, ms: Any, settings: Any,
         known_terms: set[str] | None = None,
         timeout: float = 4.0) -> dict[str, Any]:
    """Explicit user action: build/refresh the cache without translating.

    ``prepare`` has a hard per-run budget. Loop a few batches so an explicit
    scan actually reaches the whole book instead of the old first 60 names.
    """
    units = list(ms.all_units())
    total = {"candidates": 0, "queried": 0, "found": 0, "keep_original": 0,
             "timed_out": 0, "errors": 0, "batches": 0}
    stats = {}
    for batch in range(5):
        _, stats = prepare(book_id, ms, units, settings, known_terms=known_terms,
                           timeout=timeout, retry=(batch == 0), budget_sec=60.0)
        total["batches"] += 1
        for key in ("candidates", "queried", "found", "keep_original", "timed_out", "errors"):
            total[key] += int(stats.get(key, 0) or 0)
        if not stats.get("queried") or not stats.get("candidates"):
            break
    return {**public(book_id), "stats": {**stats, **total}}


def hints_text(rows: list[dict[str, Any]]) -> str:
    confirmed, suggested, keep = [], [], []
    for r in rows:
        name = str(r.get("source", ""))
        target = str(r.get("target", "") or "")
        status = str(r.get("status", STATUS_KEEP))
        if target and status == STATUS_LOCKED:
            confirmed.append(f"{name} → {target}")
        elif target and status == STATUS_SUGGESTED:
            suggested.append(f"{name} → {target}（来源：通用搜索，置信度低，仅供判断是否与原文人物相符）")
        else:
            keep.append(name)
    lines = ["【中文译名（已核实，必须采用；含人名与民族／党派等群体称谓）】"]
    lines += confirmed or ["（无）"]
    if suggested:
        lines.append("【人名译名候选（置信度低；明显不符时一律保留拉丁原名）】")
        lines += suggested
    if keep:
        lines.append("【未查到可靠中文译名：以下人名必须原样保留拉丁原名】")
        lines.append("、".join(keep))
        lines.append("不得音译，不得改写，不得联想成任何已知中文人物名；这些名字不是你需要猜测的对象。")
    lines.append("形态规则：所有格（如 Napoleon's）与复数变化沿用词干译名，不要当成新的人名；"
                 "民族与党派等群体称谓按词典译（Athenian 是「雅典人」，Republican 是「共和党人」），"
                 "不是地名，也不是人名。")
    lines.append("人名规则：绝不能把某个人名译成另一位知名人物的名字。拿不准时保留原文，比译错更好。")
    return "\n".join(lines)


def system_block() -> str:
    """Local-only guard: effective even when every network source is unreachable."""
    return (
        "【人名硬规则】人名必须按给定译法或原样保留，不得凭印象改译成另一位知名人物；"
        "把 Stakhanov 之类的人名写成「斯大林」等任何其他人物属于严重错误。"
        "没有可靠中文译名时，原样保留拉丁原名（可用 ⟪P:原名⟫ 标注），不要自行音译。"
        "只有真正的人名才适用：句首大写的普通词（According、Accordingly、However 等）不是人名，"
        "按普通词正常翻译，绝不能因此保留英文；所有格按词干处理（Napoleon's 用 Napoleon 的译法）；"
        "民族与党派等群体称谓先查词典（Athenian 是「雅典人」，Republican 是「共和党人」），"
        "不是地名，也不是人名。"
    )


def audit(ms: Any, book_id: str = "") -> list[dict[str, Any]]:
    """Flag the reported failure class without ever editing a translation.

    Two hints are produced:
      * a famous Chinese name appears although its Latin counterpart is absent
        from this unit's source (e.g. Stakhanov -> 斯大林);
      * a name cached as "keep the original" vanished from the translated text.
    These are warnings for a human to inspect, never automatic corrections.
    """
    cached = (_load(book_id).get("items") or {}) if book_id else {}
    stop = {str(w).lower() for w in languages.stopwords(
        getattr(ms, "source_language", "en"))}
    keepers = [(k, v) for k, v in cached.items()
               if isinstance(v, dict) and v.get("status") == STATUS_KEEP and len(k) >= 5]
    # "keep the original" is only meaningful for a genuine unresolved proper
    # name. Ordinary words / group labels that happen to have a stale
    # keep-original row must not flood the report with dozens of false hints.
    keepers = [(k, v) for k, v in keepers
               if not _is_definitely_not_person(k, stop)
               and not canonical_rendering(k)]
    issues: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    # One unresolved name can occur in hundreds of units; three examples are
    # enough for a human to see the pattern, and the report stays readable.
    per_name: dict[str, int] = {}
    MAX_PER_NAME = 3
    for u in ms.all_units():
        if u.translation is None:
            continue
        src = (u.source_plain() or "").lower()
        zh = u.translation_plain() or ""
        for latin, figure in KNOWN_FIGURES:
            if figure not in zh or latin in src:
                continue
            key = (u.unit_id, "wrong_person", figure)
            if key in seen:
                continue
            seen.add(key)
            issues.append({
                "unit_id": u.unit_id, "kind": "wrong_person",
                "detail": f"译文中出现「{figure}」，但本单元原文没有 {latin}；可能是把原文人名误译成另一位知名人物。",
                "source_snippet": (u.source_plain() or "")[:120],
                "translation_snippet": zh[:120],
            })
        for name, _row in keepers:
            low = name.lower()
            if low not in src or low in zh.lower():
                continue
            if per_name.get(low, 0) >= MAX_PER_NAME:
                continue
            if not any("\u4e00" <= c <= "\u9fff" for c in zh):
                continue
            key = (u.unit_id, "unverified_rendering", name)
            if key in seen:
                continue
            seen.add(key)
            per_name[low] = per_name.get(low, 0) + 1
            issues.append({
                "unit_id": u.unit_id, "kind": "unverified_rendering",
                "detail": f"「{name}」未查到可靠中文译名，本应原样保留，但译文中已不见该拉丁原名；请核对是否被擅自音译。",
                "source_snippet": (u.source_plain() or "")[:120],
                "translation_snippet": zh[:120],
            })
    return issues[:45]
