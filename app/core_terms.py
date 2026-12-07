"""Small built-in English–Chinese dictionary for common political/historical terms.

The model is instructed to use these renderings before improvising.  It is not a
full dictionary; it covers the vocabulary that repeatedly survived untranslated
in long books (proletariat, bourgeoisie, means of production, ...).

Stage 3 (Contract v3 §3.2): ``terms_for_pair`` / ``glossary_text_for_pair``
gate the built-in glossary to ``en -> zh-*`` pairs only. For Traditional
targets the values are converted with pure-script OpenCC (``s2t``/``s2tw``/
``s2hk``), never blind phrase replacement (``s2twp``).
"""
from __future__ import annotations

from . import chinese
from .languages import is_chinese_variant, normalize_code

CORE_TERMS = {'proletariat': '无产阶级', 'proletarian': '无产者', 'proletarians': '无产者', 'bourgeoisie': '资产阶级', 'petty bourgeoisie': '小资产阶级', 'bourgeois': '资产阶级的', 'capitalism': '资本主义', 'state capitalism': '国家资本主义', 'capitalist': '资本家', 'means of production': '生产资料', 'relations of production': '生产关系', 'mode of production': '生产方式', 'productive forces': '生产力', 'surplus value': '剩余价值', 'labour power': '劳动力', 'labor power': '劳动力', 'wage labour': '雇佣劳动', 'wage labor': '雇佣劳动', 'class struggle': '阶级斗争', 'ruling class': '统治阶级', 'working class': '工人阶级', "workers' state": '工人国家', 'workers state': '工人国家', 'bureaucracy': '官僚制', 'bureaucrat': '官僚', 'bureaucratic': '官僚主义的', 'Stalinism': '斯大林主义', 'Stalinist': '斯大林主义者', 'Trotskyism': '托洛茨基主义', 'Bolshevism': '布尔什维克主义', 'Bolshevik': '布尔什维克', 'Menshevik': '孟什维克', 'Soviet': '苏维埃', 'commissar': '委员', 'central committee': '中央委员会', 'politburo': '政治局', 'collectivisation': '集体化', 'collectivization': '集体化', 'nationalisation': '国有化', 'nationalization': '国有化', 'industrialisation': '工业化', 'industrialization': '工业化', 'imperialism': '帝国主义', 'imperialist': '帝国主义的', 'monopoly': '垄断', 'finance capital': '金融资本', 'market': '市场', 'planned economy': '计划经济', 'five-year plan': '五年计划', 'trade union': '工会', 'strike': '罢工', 'revolution': '革命', 'counter-revolution': '反革命', 'counterrevolution': '反革命', 'reform': '改革', 'social democracy': '社会民主主义', 'social democrat': '社会民主主义者', 'fascism': '法西斯主义', 'fascist': '法西斯主义者', ' dictatorship of the proletariat ': '无产阶级专政', 'dictatorship of the proletariat': '无产阶级专政', 'communism': '共产主义', 'communist': '共产主义者', 'socialism': '社会主义', 'socialist': '社会主义者', 'labour movement': '工人运动', 'labor movement': '工人运动', 'class consciousness': '阶级意识', 'false consciousness': '虚假意识', 'alienation': '异化', 'commodity': '商品', 'commodity fetishism': '商品拜物教', 'exploitation': '剥削', 'accumulation': '积累', 'capital accumulation': '资本积累', 'crisis of capitalism': '资本主义危机', 'reformism': '改良主义', 'vanguard': '先锋队', 'party': '党', 'state': '国家', 'nation': '民族', 'national question': '民族问题', 'self-determination': '自决', 'colonialism': '殖民主义', 'imperialist war': '帝国主义战争', 'world revolution': '世界革命', 'permanent revolution': '不断革命', 'uneven development': '不平衡发展', 'labour aristocracy': '工人贵族', 'labor aristocracy': '工人贵族', 'trade-union bureaucracy': '工会官僚', "workers' control": '工人监督', 'workers control': '工人监督', 'soviet power': '苏维埃政权', 'red army': '红军', 'white army': '白军', 'civil war': '内战', 'purge': '清洗', 'show trial': '公审', 'labour camp': '劳改营', 'labor camp': '劳改营', 'gulag': '古拉格', 'collective farm': '集体农庄', 'kolkhoz': '集体农庄', 'soviet union': '苏联', 'ussr': '苏联', 'russia': '俄国', 'russian': '俄国的'}

CORE_GLOSSARY_TEXT = "基础英汉词典（以下常见词必须采用给定译法，不得保留英文）：\n" + "\n".join(
    f"- {k} → {v}" for k, v in CORE_TERMS.items()
)

# Pure-script OpenCC modes only — never s2twp / tw2sp.
_PURE_MODE = {
    "zh-Hant": "s2t",
    "zh-TW": "s2tw",
    "zh-HK": "s2hk",
}


def _norm(lang: str | None) -> str:
    try:
        return normalize_code(lang or "zh-Hans")
    except Exception:
        return "zh-Hans"


def terms_for_pair(source_lang: str, target_lang: str = "zh-Hans") -> dict[str, str]:
    """Return the built-in glossary for a language pair (empty if unsupported)."""
    src = _norm(source_lang)
    tgt = _norm(target_lang)
    if src != "en" or not is_chinese_variant(tgt):
        return {}
    if tgt == "zh-Hans":
        return dict(CORE_TERMS)
    mode = _PURE_MODE.get(tgt, "s2t")
    out: dict[str, str] = {}
    for key, value in CORE_TERMS.items():
        try:
            out[key] = chinese.convert(value, mode)
        except Exception:
            out[key] = value
    return out


def glossary_text_for_pair(source_lang: str, target_lang: str = "zh-Hans") -> str:
    """Formatted glossary string for ``en -> zh-*``; empty for other pairs."""
    terms = terms_for_pair(source_lang, target_lang)
    if not terms:
        return ""
    return "基础英汉词典（以下常见词必须采用给定译法，不得保留英文）：\n" + "\n".join(
        f"- {k} → {v}" for k, v in terms.items()
    )
