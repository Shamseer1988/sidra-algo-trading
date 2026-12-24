"""Which instruments move together, so the day cannot bet on one thing three times.

On 9 November the account opened four positions at 09:37:01. Three of them --
SBIN, PNB and BANKBARODA -- were PSU banks. That is not three trades. It is one
trade at three times the size, because those three stops do not fail
independently: one move in the PSU banking pack takes all of them.

The watchlist ranking cannot prevent it and should not try. It scores liquidity,
volatility, gap and trend (``universe.rank_universe``), and on a day the banks
are moving the banks genuinely *are* the best candidates -- most volume, cleanest
trends. Forcing one name per sector into the ranking would mean trading a share
that is not moving in place of one that is. The concentration is a risk to bound
at the moment of the trade, not a flaw in the selection.

**Grouped by what co-moves intraday, not by what a GICS table calls them.**
ADANIENT and ADANIPORTS are different industries and move on the same group
news. PFC, RECLTD and IRFC are three different businesses on paper and one
PSU-financing theme in practice. Private and public sector banks are kept in one
BANK group rather than split: they diverge on theme days and still all follow
BANKNIFTY, and a cap is worth more when it is drawn wide.

**An unmapped instrument is its own group.** It is never pooled with another,
so an out-of-date map can never cause a wrong refusal -- it only fails to
protect, and ``watchlist.py`` says so by name on every run. The map belongs to
the watchlist; when one changes, so does the other. A test fails until every
share in ``nifty200.csv`` and ``top_traded_500.csv`` has a group.
"""

from __future__ import annotations

# Instrument -> group, by trading symbol. Confirmed with Shamseer on 9 November:
# IRFC sits with the PSU financiers rather than with the railway names, and
# IDFCFIRSTB stays in BANK.
SECTORS: dict[str, str] = {
    # Everything that follows BANKNIFTY. Seven of the twenty-seven.
    "AXISBANK": "BANK",
    "ICICIBANK": "BANK",
    "HDFCBANK": "BANK",
    "SBIN": "BANK",
    "BANKBARODA": "BANK",
    "PNB": "BANK",
    "IDFCFIRSTB": "BANK",
    # NIFTY METAL. Global commodity prices and China news move these together
    # more tightly than almost anything else on the list.
    "TATASTEEL": "METAL",
    "HINDALCO": "METAL",
    "JSWSTEEL": "METAL",
    "VEDL": "METAL",
    # The PSU power-financing pack. Three names, one theme.
    "PFC": "PSU_FIN",
    "RECLTD": "PSU_FIN",
    "IRFC": "PSU_FIN",
    # Railway capex.
    "RVNL": "RAILWAY",
    "IRCTC": "RAILWAY",
    # Defence orders.
    "HAL": "DEFENCE",
    "BEL": "DEFENCE",
    # A group, not a sector, and the strongest co-movement of the three.
    "ADANIENT": "ADANI",
    "ADANIPORTS": "ADANI",
    # One name each; grouped anyway so the map reads as a whole and a second
    # name in any of them has an obvious home.
    "BAJFINANCE": "NBFC",
    "TATAPOWER": "POWER",
    "M&M": "AUTO",
    "INFY": "IT",
    "RELIANCE": "ENERGY",
    "LT": "INFRA",
    "BHARTIARTL": "TELECOM",
    # The 16 November watchlist: a sector-balanced list of liquid F&O names, so a
    # falling day has defensives (pharma, FMCG, IT) to be long in, not only
    # high-beta names to be short in. Names that left the watchlist stay above:
    # history still resolves through this map.
    "KOTAKBANK": "BANK",
    "SHRIRAMFIN": "NBFC",
    "JIOFIN": "NBFC",
    "TECHM": "IT",
    "HCLTECH": "IT",
    "SUNPHARMA": "PHARMA",
    "DRREDDY": "PHARMA",
    "AUROPHARMA": "PHARMA",
    "ITC": "FMCG",
    "HINDUNILVR": "FMCG",
    "NESTLEIND": "FMCG",
    "TMPV": "AUTO",
    "ASHOKLEY": "AUTO",
    "ONGC": "ENERGY",
    "COALINDIA": "ENERGY",
    "NTPC": "POWER",
    "BHEL": "INFRA",
    "ETERNAL": "CONSUMER",
    "AMBUJACEM": "CEMENT",
    "DLF": "REALTY",
    # The NIFTY 200 watchlist (3-4 December): every remaining member, grouped as in
    # the draft Shamseer approved on 6 December. The groups above are unchanged.
    # More banks. Private and PSU stay in one BANK group, as decided on 9 November.
    "AUBANK": "BANK",
    "BANKINDIA": "BANK",
    "MAHABANK": "BANK",
    "CANBK": "BANK",
    "FEDERALBNK": "BANK",
    "INDIANB": "BANK",
    "INDUSINDBK": "BANK",
    "UNIONBANK": "BANK",
    "YESBANK": "BANK",
    # Lenders and the Bajaj holding companies.
    "BAJAJFINSV": "NBFC",
    "BAJAJHLDNG": "NBFC",
    "CHOLAFIN": "NBFC",
    "ABCAPITAL": "NBFC",
    "LTF": "NBFC",
    "LICHSGFIN": "NBFC",
    "M&MFIN": "NBFC",
    "MUTHOOTFIN": "NBFC",
    "SBICARD": "NBFC",
    "TATACAP": "NBFC",
    # IREDA: the same PSU financing theme as PFC and REC.
    "IREDA": "PSU_FIN",
    # Life and general insurers.
    "HDFCLIFE": "INSURANCE",
    "SBILIFE": "INSURANCE",
    "ICICIGI": "INSURANCE",
    "LICI": "INSURANCE",
    "MFSL": "INSURANCE",
    # Exchanges, brokers and asset managers. They move on market volumes and flows.
    "BSE": "CAP_MARKETS",
    "MCX": "CAP_MARKETS",
    "HDFCAMC": "CAP_MARKETS",
    "ICICIAMC": "CAP_MARKETS",
    "360ONE": "CAP_MARKETS",
    "MOTILALOFS": "CAP_MARKETS",
    "GROWW": "CAP_MARKETS",
    # IT services.
    "TCS": "IT",
    "WIPRO": "IT",
    "COFORGE": "IT",
    "MPHASIS": "IT",
    "PERSISTENT": "IT",
    "OFSS": "IT",
    "LTM": "IT",
    # Pharma.
    "CIPLA": "PHARMA",
    "DIVISLAB": "PHARMA",
    "LUPIN": "PHARMA",
    "ZYDUSLIFE": "PHARMA",
    "TORNTPHARM": "PHARMA",
    "MANKIND": "PHARMA",
    "GLENMARK": "PHARMA",
    "BIOCON": "PHARMA",
    "LAURUSLABS": "PHARMA",
    # Hospital chains. They move apart from pharma.
    "APOLLOHOSP": "HOSPITAL",
    "MAXHEALTH": "HOSPITAL",
    "FORTIS": "HOSPITAL",
    # Staples, including tobacco, liquor and beverages.
    "BRITANNIA": "FMCG",
    "COLPAL": "FMCG",
    "DABUR": "FMCG",
    "GODREJCP": "FMCG",
    "MARICO": "FMCG",
    "TATACONSUM": "FMCG",
    "PATANJALI": "FMCG",
    "GODFRYPHLP": "FMCG",
    "RADICO": "FMCG",
    "UNITDSPR": "FMCG",
    "VBL": "FMCG",
    # Vehicle makers. TMCV (Tata commercial vehicles) sits with ASHOKLEY.
    "MARUTI": "AUTO",
    "BAJAJ-AUTO": "AUTO",
    "EICHERMOT": "AUTO",
    "HEROMOTOCO": "AUTO",
    "TVSMOTOR": "AUTO",
    "HYUNDAI": "AUTO",
    "TMCV": "AUTO",
    # Auto parts and tyres.
    "BOSCHLTD": "AUTO_ANC",
    "MOTHERSON": "AUTO_ANC",
    "BHARATFORG": "AUTO_ANC",
    "EXIDEIND": "AUTO_ANC",
    "MRF": "AUTO_ANC",
    "TIINDIA": "AUTO_ANC",
    # Metals and mining. HINDZINC and VAML are Vedanta group, beside VEDL.
    "JINDALSTEL": "METAL",
    "SAIL": "METAL",
    "NMDC": "METAL",
    "NATIONALUM": "METAL",
    "HINDCOPPER": "METAL",
    "HINDZINC": "METAL",
    "VAML": "METAL",
    # The other Adani names. ATGL goes with the group, not with gas.
    "ADANIENSOL": "ADANI",
    "ADANIGREEN": "ADANI",
    "ADANIPOWER": "ADANI",
    "ATGL": "ADANI",
    # Upstream oil and gas. They move with crude, against the OMCs.
    "GAIL": "ENERGY",
    "OIL": "ENERGY",
    # Oil marketing companies. When crude rises they fall while upstream rises, so they are not ENERGY.
    "BPCL": "OMC",
    "HINDPETRO": "OMC",
    "IOC": "OMC",
    # Power generation and transmission.
    "NHPC": "POWER",
    "NLCINDIA": "POWER",
    "POWERGRID": "POWER",
    "JSWENERGY": "POWER",
    # Wind and solar equipment makers.
    "SUZLON": "RENEWABLE",
    "WAAREEENER": "RENEWABLE",
    "PREMIERENE": "RENEWABLE",
    # Power equipment, transmission and distribution, and cables. They move on the same capex theme.
    "ABB": "ELECTRICAL",
    "SIEMENS": "ELECTRICAL",
    "ENRIN": "ELECTRICAL",
    "CGPOWER": "ELECTRICAL",
    "GVT&D": "ELECTRICAL",
    "POWERINDIA": "ELECTRICAL",
    "CUMMINSIND": "ELECTRICAL",
    "APARINDS": "ELECTRICAL",
    "KEI": "ELECTRICAL",
    "POLYCAB": "ELECTRICAL",
    # Defence shipyards, missiles and explosives.
    "BDL": "DEFENCE",
    "MAZDOCK": "DEFENCE",
    "COCHINSHIP": "DEFENCE",
    "SOLARINDS": "DEFENCE",
    # CONCOR: rail freight.
    "CONCOR": "RAILWAY",
    # Airports.
    "GMRAIRPORT": "INFRA",
    # One name for now.
    "INDIGO": "AVIATION",
    # Cement.
    "ULTRACEMCO": "CEMENT",
    "GRASIM": "CEMENT",
    # Property developers.
    "GODREJPROP": "REALTY",
    "LODHA": "REALTY",
    "OBEROIRLTY": "REALTY",
    "PHOENIXLTD": "REALTY",
    "PRESTIGE": "REALTY",
    # Telecom and towers.
    "IDEA": "TELECOM",
    "INDUSTOWER": "TELECOM",
    "TATACOMM": "TELECOM",
    # Speciality and agro chemicals.
    "SRF": "CHEMICALS",
    "PIIND": "CHEMICALS",
    "UPL": "CHEMICALS",
    # Paints, adhesives, pipes and tubes.
    "ASIANPAINT": "BUILDING",
    "PIDILITIND": "BUILDING",
    "ASTRAL": "BUILDING",
    "SUPREMEIND": "BUILDING",
    "APLAPOLLO": "BUILDING",
    # Appliances and electronics makers.
    "HAVELLS": "DURABLES",
    "VOLTAS": "DURABLES",
    "BLUESTARCO": "DURABLES",
    "DIXON": "DURABLES",
    "LGEINDIA": "DURABLES",
    # Retail, apparel, jewellery, restaurants and hotels.
    "DMART": "RETAIL",
    "TRENT": "RETAIL",
    "VMM": "RETAIL",
    "TITAN": "RETAIL",
    "KALYANKJIL": "RETAIL",
    "PAGEIND": "RETAIL",
    "JUBLFOOD": "RETAIL",
    "INDHOTEL": "RETAIL",
    # New-age internet names, beside ETERNAL.
    "SWIGGY": "CONSUMER",
    "NYKAA": "CONSUMER",
    "MEESHO": "CONSUMER",
    "LENSKART": "CONSUMER",
    "PAYTM": "CONSUMER",
    "POLICYBZR": "CONSUMER",
    "NAUKRI": "CONSUMER",
    # The rest of the 500 most traded shares (24 December). The watchlist grew from the
    # NIFTY 200 to 500 on 16 December and these 306 had no group, so the ceiling did
    # not bound them. Grouped from NSE's own industry, moved only where the share
    # clearly trades with another group. Nothing above changed.
    # Small private and small finance banks.
    "KARURVYSYA": "BANK",
    "RBLBANK": "BANK",
    "CUB": "BANK",
    "BANDHANBNK": "BANK",
    "UJJIVANSFB": "BANK",
    "SOUTHBANK": "BANK",
    "J&KBANK": "BANK",
    "KTKBANK": "BANK",
    "DCBBANK": "BANK",
    # Lenders, housing finance and an investment holding company.
    "IIFL": "NBFC",
    "MANAPPURAM": "NBFC",
    "CGCL": "NBFC",
    "TFCILTD": "NBFC",
    "SAMMAANCAP": "NBFC",
    "POONAWALLA": "NBFC",
    "SGFIN": "NBFC",
    "TATAINVEST": "NBFC",
    "IFCI": "NBFC",
    "PNBHOUSING": "NBFC",
    "CREDITACC": "NBFC",
    "UGROCAP": "NBFC",
    "PIRAMALFIN": "NBFC",
    "APTUS": "NBFC",
    "PAISALO": "NBFC",
    # HUDCO: the same PSU financing theme as PFC and REC.
    "HUDCO": "PSU_FIN",
    "ICICILIFE": "INSURANCE",
    # Brokers, depositories, registrars, fund and wealth managers, and the power exchange.
    "ANGELONE": "CAP_MARKETS",
    "CDSL": "CAP_MARKETS",
    "NAM-INDIA": "CAP_MARKETS",
    "CAMS": "CAP_MARKETS",
    "KFINTECH": "CAP_MARKETS",
    "CHOICEIN": "CAP_MARKETS",
    "IEX": "CAP_MARKETS",
    "ANANDRATHI": "CAP_MARKETS",
    "SBIFUNDS": "CAP_MARKETS",
    "NUVAMA": "CAP_MARKETS",
    "IIFLCAPS": "CAP_MARKETS",
    "EDELWEISS": "CAP_MARKETS",
    # New-age internet and fintech names, beside PAYTM and NAUKRI.
    "MONEYVIEW": "CONSUMER",
    "PINELABS": "CONSUMER",
    "MOBIKWIK": "CONSUMER",
    "URBANCO": "CONSUMER",
    "PWL": "CONSUMER",
    "CARTRADE": "CONSUMER",
    "FIRSTCRY": "CONSUMER",
    "YATRA": "CONSUMER",
    # IT services, software, data centres, distribution and outsourcing.
    "QUICKHEAL": "IT",
    "NETWEB": "IT",
    "TATAELXSI": "IT",
    "BBOX": "IT",
    "SAKSOFT": "IT",
    "IVALUE": "IT",
    "KPITTECH": "IT",
    "CYIENT": "IT",
    "INTELLECT": "IT",
    "HAPPSTMNDS": "IT",
    "TATATECH": "IT",
    "AURIONPRO": "IT",
    "BSOFT": "IT",
    "E2E": "IT",
    "63MOONS": "IT",
    "ESDS": "IT",
    "LTTS": "IT",
    "MOSCHIP": "IT",
    "ZENSARTECH": "IT",
    "TANLA": "IT",
    "RSYSTEMS": "IT",
    "REDINGTON": "IT",
    "FSL": "IT",
    # Drug makers, contract researchers and medical supplies.
    "WOCKPHARMA": "PHARMA",
    "ACUTAAS": "PHARMA",
    "COHANCE": "PHARMA",
    "PPLPHARMA": "PHARMA",
    "SAILIFE": "PHARMA",
    "SHUKRAMED": "PHARMA",
    "EMCURE": "PHARMA",
    "ANTHEM": "PHARMA",
    "GRANULES": "PHARMA",
    "NEULANDLAB": "PHARMA",
    "BAJAJHCARE": "PHARMA",
    "GLAND": "PHARMA",
    "SHILPAMED": "PHARMA",
    "AARTIPHARM": "PHARMA",
    "SYMBIOTEC": "PHARMA",
    "ALKEM": "PHARMA",
    "IPCALAB": "PHARMA",
    "HIKAL": "PHARMA",
    "INDOCO": "PHARMA",
    "APLLTD": "PHARMA",
    "ONESOURCE": "PHARMA",
    "RUBICON": "PHARMA",
    "NATCOPHARM": "PHARMA",
    "KOPRAN": "PHARMA",
    "SYNGENE": "PHARMA",
    "INDGN": "PHARMA",
    "VIYASH": "PHARMA",
    # Hospitals, clinics and diagnostics.
    "ASTERDM": "HOSPITAL",
    "JLHL": "HOSPITAL",
    "LALPATHLAB": "HOSPITAL",
    "MANIPALHOS": "HOSPITAL",
    "MOLBIO": "HOSPITAL",
    "MEDANTA": "HOSPITAL",
    "THYROCARE": "HOSPITAL",
    "NH": "HOSPITAL",
    "JSLL": "HOSPITAL",
    # Food, personal care, liquor and shrimp.
    "CUPID": "FMCG",
    "AVANTIFEED": "FMCG",
    "PARAGMILK": "FMCG",
    "LTFOODS": "FMCG",
    "HONASA": "FMCG",
    "ABDL": "FMCG",
    "ADFFOODS": "FMCG",
    "TI": "FMCG",
    "APEX": "FMCG",
    # Sugar mills. They move on cane, export and ethanol policy.
    "BALRAMCHIN": "SUGAR",
    "DHAMPURSUG": "SUGAR",
    # Vehicle makers.
    "ATHERENERG": "AUTO",
    "FORCEMOT": "AUTO",
    # Auto parts, forgings and tyres.
    "SONACOMS": "AUTO_ANC",
    "UNOMINDA": "AUTO_ANC",
    "SANSERA": "AUTO_ANC",
    "BANCOINDIA": "AUTO_ANC",
    "ENDURANCE": "AUTO_ANC",
    "CARRARO": "AUTO_ANC",
    "DHOOTTRANS": "AUTO_ANC",
    "BELRISE": "AUTO_ANC",
    "RKFORGE": "AUTO_ANC",
    "CRAFTSMAN": "AUTO_ANC",
    "MINDACORP": "AUTO_ANC",
    "SCHAEFFLER": "AUTO_ANC",
    "NELCAST": "AUTO_ANC",
    "APOLLOTYRE": "AUTO_ANC",
    "RICOAUTO": "AUTO_ANC",
    "TENNIND": "AUTO_ANC",
    "SHRIPISTON": "AUTO_ANC",
    "GALAPREC": "AUTO_ANC",
    "GABRIEL": "AUTO_ANC",
    "ROLEXRINGS": "AUTO_ANC",
    "INDNIPPON": "AUTO_ANC",
    "HEROMOTORS": "AUTO_ANC",
    "HAPPYFORGE": "AUTO_ANC",
    # Defence electronics, aerospace, shipyards and drones.
    "DATAPATTNS": "DEFENCE",
    "PARAS": "DEFENCE",
    "APOLLO": "DEFENCE",
    "BEML": "DEFENCE",
    "MTARTECH": "DEFENCE",
    "AZAD": "DEFENCE",
    "ZENTEC": "DEFENCE",
    "TONBO": "DEFENCE",
    "GRSE": "DEFENCE",
    "PTCIL": "DEFENCE",
    "ASTRAMICRO": "DEFENCE",
    "AEQUS": "DEFENCE",
    "IDEAFORGE": "DEFENCE",
    # Wagons and train-control makers.
    "JWL": "RAILWAY",
    "TITAGARH": "RAILWAY",
    "HBLENGINE": "RAILWAY",
    "QUADFUTURE": "RAILWAY",
    "MVELECTRO": "RAILWAY",
    # Transformers, turbines, gensets, cables, and transmission contractors.
    "TDPOWERSYS": "ELECTRICAL",
    "HPL": "ELECTRICAL",
    "MARSONS": "ELECTRICAL",
    "DIACABS": "ELECTRICAL",
    "RRKABEL": "ELECTRICAL",
    "KANOHAR": "ELECTRICAL",
    "KSHINTL": "ELECTRICAL",
    "FINCABLES": "ELECTRICAL",
    "KIRLOSENG": "ELECTRICAL",
    "TEMPSENS": "ELECTRICAL",
    "MARINE": "ELECTRICAL",
    "QPOWER": "ELECTRICAL",
    "TRITURBINE": "ELECTRICAL",
    "KEC": "ELECTRICAL",
    "TECHNOE": "ELECTRICAL",
    # Solar makers, installers and a solar generator.
    "VIKRAMSOLR": "RENEWABLE",
    "WAAREERTL": "RENEWABLE",
    "SHAKTIPUMP": "RENEWABLE",
    "EMMVEE": "RENEWABLE",
    "BORORENEW": "RENEWABLE",
    "ACMESOLAR": "RENEWABLE",
    # Industrial machinery and components: a general capital-goods group.
    "GREAVESCOT": "ENGINEERING",
    "ZETWERK": "ENGINEERING",
    "CARBORUNIV": "ENGINEERING",
    "THERMAX": "ENGINEERING",
    "INDOMIM": "ENGINEERING",
    "INOXINDIA": "ENGINEERING",
    "PRAJIND": "ENGINEERING",
    "TIMETECHNO": "ENGINEERING",
    "JYOTICNC": "ENGINEERING",
    "GMMPFAUDLR": "ENGINEERING",
    "VESUVIUS": "ENGINEERING",
    "ACE": "ENGINEERING",
    "AEROFLEX": "ENGINEERING",
    "BONFIG": "ENGINEERING",
    "BALUFORGE": "ENGINEERING",
    "ROTO": "ENGINEERING",
    "LLOYDSENGG": "ENGINEERING",
    "AIAENG": "ENGINEERING",
    # Steel, pipes, iron ore, and the graphite electrodes that follow steel.
    "HEGAM": "METAL",
    "GRAPHITE": "METAL",
    "RATNAVEER": "METAL",
    "WELCORP": "METAL",
    "MANAKCOAT": "METAL",
    "AONESTEELS": "METAL",
    "LLOYDSME": "METAL",
    # Electronics makers and appliances, beside DIXON.
    "KAYNES": "DURABLES",
    "SYRMA": "DURABLES",
    "CENTUM": "DURABLES",
    "AVALON": "DURABLES",
    "CPPLUS": "DURABLES",
    "AMBER": "DURABLES",
    "CROMPTON": "DURABLES",
    "PGEL": "DURABLES",
    "SHAILY": "DURABLES",
    # Paints, tubes and glass, beside ASIANPAINT and APLAPOLLO.
    "SAMBHV": "BUILDING",
    "SGMART": "BUILDING",
    "GLASSWALL": "BUILDING",
    "SHALPAINTS": "BUILDING",
    "BERGEPAINT": "BUILDING",
    "INDIGOPNTS": "BUILDING",
    "JSWCEMENT": "CEMENT",
    "SHREECEM": "CEMENT",
    "DALBHARAT": "CEMENT",
    # Builders, contractors, water works and a building-material supplier.
    "AFCONS": "INFRA",
    "EPACKPEB": "INFRA",
    "ENGINERSIN": "INFRA",
    "HGINFRA": "INFRA",
    "NBCC": "INFRA",
    "ASHOKA": "INFRA",
    "TECHNOCRAF": "INFRA",
    "BLKASHYAP": "INFRA",
    "ARIS": "INFRA",
    "WABAG": "INFRA",
    "SFCTECH": "INFRA",
    # Speciality chemicals and fertilisers.
    "NAVINFLUOR": "CHEMICALS",
    "BLSPOLY": "CHEMICALS",
    "HSCL": "CHEMICALS",
    "TATACHEM": "CHEMICALS",
    "FLUOROCHEM": "CHEMICALS",
    "PARADEEP": "CHEMICALS",
    "CHEMPLASTS": "CHEMICALS",
    "AETHER": "CHEMICALS",
    "ANURAS": "CHEMICALS",
    "APCOTEXIND": "CHEMICALS",
    "SWANCORP": "CHEMICALS",
    "DEEPAKFERT": "CHEMICALS",
    "PRIVISCL": "CHEMICALS",
    "SUDEEPPHRM": "CHEMICALS",
    "COROMANDEL": "CHEMICALS",
    "NEOGEN": "CHEMICALS",
    "RAIN": "CHEMICALS",
    "ACI": "CHEMICALS",
    "TINNARUBR": "CHEMICALS",
    "ANDHRSUGAR": "CHEMICALS",
    # Stores, jewellery, hotels, travel and leisure, beside TITAN and INDHOTEL.
    "V2RETAIL": "RETAIL",
    "STYLEBAAZA": "RETAIL",
    "SKYGOLD": "RETAIL",
    "LALITHAA": "RETAIL",
    "VAIBHAVGBL": "RETAIL",
    "KDDL": "RETAIL",
    "GOLDIAM": "RETAIL",
    "IGIL": "RETAIL",
    "ITCHOTELS": "RETAIL",
    "EIHOTEL": "RETAIL",
    "THELEELA": "RETAIL",
    "LEMONTREE": "RETAIL",
    "THOMASCOOK": "RETAIL",
    "DELTACORP": "RETAIL",
    "BLS": "RETAIL",
    "HUBTOWN": "REALTY",
    "VEEGALAND": "REALTY",
    "AGIIL": "REALTY",
    "BRIGADE": "REALTY",
    "ANANTRAJ": "REALTY",
    "SIGNATURE": "REALTY",
    "AJMERA": "REALTY",
    # Telecom services and equipment.
    "JPL": "TELECOM",
    "TEJASNET": "TELECOM",
    "ITI": "TELECOM",
    "PVRINOX": "MEDIA",
    "PFOCUS": "MEDIA",
    "ZEEL": "MEDIA",
    "SUNTV": "MEDIA",
    "TIPSMUSIC": "MEDIA",
    # Couriers, shipping and ports.
    "DELHIVERY": "LOGISTICS",
    "SHADOWFAX": "LOGISTICS",
    "SHIPROCKET": "LOGISTICS",
    "JSWINFRA": "LOGISTICS",
    "GESHIP": "LOGISTICS",
    "SHREEJISPG": "LOGISTICS",
    "SCI": "LOGISTICS",
    # Garments and home textiles. They move on US tariffs and cotton.
    "KITEX": "TEXTILE",
    "WELSPUNLIV": "TEXTILE",
    "GOKEX": "TEXTILE",
    "SBC": "TEXTILE",
    "ICIL": "TEXTILE",
    "KPRMILL": "TEXTILE",
    "FAZE3Q": "TEXTILE",
    "PDSL": "TEXTILE",
    "PGIL": "TEXTILE",
    # Gas terminals beside GAIL, and COALINDIA's own subsidiary.
    "PETRONET": "ENERGY",
    "AEGISLOG": "ENERGY",
    "CMPDI": "ENERGY",
    # Refiners. Like the oil marketers they gain when crude falls.
    "CHENNPETRO": "OMC",
    "MRPL": "OMC",
    "SJVN": "POWER",
}

# What a broker appends to a tradable name. Upstox reports the instrument token
# in this field and Firstock a name like "SBIN-EQ"; both reach here.
_SUFFIXES = ("-EQ", "-BE", "-BZ")


def normalise(symbol: str | None) -> str:
    """A trading symbol in the one spelling this map is keyed by."""
    if not symbol:
        return ""
    name = symbol.strip().upper()
    for suffix in _SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def sector_of(symbol: str | None) -> str:
    """The group this instrument belongs to.

    An unmapped name becomes a group of its own -- ``UNMAPPED:RVNL`` -- rather
    than sharing one ``UNKNOWN`` bucket with every other unmapped name. Sharing
    would pool two unrelated shares and refuse the second of them, which is a
    wrong refusal caused by a stale map; this way a stale map costs protection
    it was never given, and nothing else.
    """
    name = normalise(symbol)
    if not name:
        return "UNMAPPED:"
    return SECTORS.get(name, f"UNMAPPED:{name}")


def is_mapped(symbol: str | None) -> bool:
    return normalise(symbol) in SECTORS


def unmapped(symbols: list[str]) -> list[str]:
    """The names a watchlist carries that this map does not know, for a report."""
    return sorted({normalise(item) for item in symbols if item and not is_mapped(item)})


def members(group: str) -> list[str]:
    return sorted(name for name, value in SECTORS.items() if value == group)
