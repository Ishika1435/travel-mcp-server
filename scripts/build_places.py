"""Build src/receipts/data/places.csv, the global city reference data (D49). Run by hand, once.

    pip install timezonefinder          # build-time only, not a runtime dependency
    python scripts/build_places.py --airports airports.csv --countries countries.csv

The inputs are OurAirports' public-domain airports.csv and countries.csv
(https://davidmegginson.github.io/ourairports-data/). Nothing is downloaded at runtime.

How cities are chosen, deterministically:
  1. CURATED: major tourist and business cities, with their main airport, other airports,
     aliases and tier. Their position, country and time zone come from OurAirports.
  2. The 10 original Indian cities keep their exact records from cities.py (the legacy seed's
     prices depend on their coordinates); they are written with tier and time zone only.
  3. FILL up to --target cities from the remaining large airports with scheduled service,
     taking one per country in turn, so coverage is broad. An airport within 40 km of a city
     already chosen is the same city (for example a second airport) and is skipped.
Every place is reference data for synthetic inventory; nothing here is a real schedule.
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
from collections import defaultdict
from pathlib import Path

LEGACY = {"DEL", "BOM", "BLR", "MAA", "CCU", "HYD", "GOI", "JAI", "COK", "VNS"}
LEGACY_TIER = {"DEL": "hub", "BOM": "hub", "BLR": "major", "MAA": "major", "CCU": "major",
               "HYD": "major", "GOI": "major", "JAI": "major", "COK": "major", "VNS": "regional"}
LEGACY_LEISURE = {"GOI", "JAI", "COK", "VNS"}
LEGACY_NAME = {"DEL": "Delhi", "BOM": "Mumbai", "BLR": "Bengaluru", "MAA": "Chennai",
               "CCU": "Kolkata", "HYD": "Hyderabad", "GOI": "Goa", "JAI": "Jaipur",
               "COK": "Kochi", "VNS": "Varanasi"}

# name, main airport, other airports (space-separated), aliases ("|"-separated),
# tier (H hub / M major), leisure
CURATED: list[tuple[str, str, str, str, str, bool]] = [
    # Europe
    ("London", "LHR", "LGW STN LTN LCY", "londres", "H", False),
    ("Paris", "CDG", "ORY", "", "H", False),
    ("Frankfurt", "FRA", "", "", "H", False),
    ("Amsterdam", "AMS", "", "", "H", False),
    ("Istanbul", "IST", "SAW", "constantinople", "H", False),
    ("Madrid", "MAD", "", "", "H", False),
    ("Barcelona", "BCN", "", "", "M", True),
    ("Rome", "FCO", "CIA", "roma", "H", True),
    ("Milan", "MXP", "LIN BGY", "milano", "M", False),
    ("Venice", "VCE", "", "venezia", "M", True),
    ("Florence", "FLR", "", "firenze", "M", True),
    ("Naples", "NAP", "", "napoli", "M", True),
    ("Munich", "MUC", "", "munchen|muenchen", "H", False),
    ("Berlin", "BER", "", "", "M", False),
    ("Hamburg", "HAM", "", "", "M", False),
    ("Zurich", "ZRH", "", "zuerich", "H", False),
    ("Geneva", "GVA", "", "geneve", "M", False),
    ("Vienna", "VIE", "", "wien", "H", False),
    ("Prague", "PRG", "", "praha", "M", True),
    ("Budapest", "BUD", "", "", "M", True),
    ("Warsaw", "WAW", "", "warszawa", "M", False),
    ("Krakow", "KRK", "", "cracow", "M", True),
    ("Copenhagen", "CPH", "", "kobenhavn", "H", False),
    ("Stockholm", "ARN", "", "", "M", False),
    ("Oslo", "OSL", "", "", "M", False),
    ("Helsinki", "HEL", "", "", "M", False),
    ("Reykjavik", "KEF", "", "iceland", "M", True),
    ("Dublin", "DUB", "", "", "M", False),
    ("Edinburgh", "EDI", "", "", "M", True),
    ("Manchester", "MAN", "", "", "M", False),
    ("Brussels", "BRU", "", "bruxelles", "M", False),
    ("Lisbon", "LIS", "", "lisboa", "M", True),
    ("Porto", "OPO", "", "oporto", "M", True),
    ("Athens", "ATH", "", "athina", "H", True),
    ("Santorini", "JTR", "", "thira", "M", True),
    ("Nice", "NCE", "", "cote d'azur", "M", True),
    ("Lyon", "LYS", "", "", "M", False),
    ("Seville", "SVQ", "", "sevilla", "M", True),
    ("Malaga", "AGP", "", "costa del sol", "M", True),
    ("Palma de Mallorca", "PMI", "", "mallorca|majorca|palma", "M", True),
    ("Dubrovnik", "DBV", "", "", "M", True),
    ("Split", "SPU", "", "", "M", True),
    ("Valletta", "MLA", "", "malta", "M", True),
    ("Moscow", "SVO", "DME VKO", "moskva", "H", False),
    ("Saint Petersburg", "LED", "", "st petersburg", "M", True),
    ("Bucharest", "OTP", "", "", "M", False),
    ("Sofia", "SOF", "", "", "M", False),
    ("Belgrade", "BEG", "", "beograd", "M", False),
    ("Tbilisi", "TBS", "", "", "M", True),
    ("Baku", "GYD", "", "", "M", False),
    ("Yerevan", "EVN", "", "", "M", False),
    ("Kyiv", "KBP", "", "kiev", "M", False),
    ("Riga", "RIX", "", "", "M", False),
    ("Tallinn", "TLL", "", "", "M", False),
    ("Vilnius", "VNO", "", "", "M", False),
    ("Antalya", "AYT", "", "", "M", True),
    ("Cappadocia", "NAV", "", "nevsehir|goreme", "M", True),
    # Middle East and Africa
    ("Dubai", "DXB", "DWC", "", "H", True),
    ("Abu Dhabi", "AUH", "", "", "H", False),
    ("Doha", "DOH", "", "qatar", "H", False),
    ("Muscat", "MCT", "", "oman", "M", True),
    ("Riyadh", "RUH", "", "", "M", False),
    ("Jeddah", "JED", "", "", "M", False),
    ("Bahrain", "BAH", "", "manama", "M", False),
    ("Kuwait City", "KWI", "", "kuwait", "M", False),
    ("Tel Aviv", "TLV", "", "", "M", False),
    ("Amman", "AMM", "", "petra|jordan", "M", True),
    ("Cairo", "CAI", "", "", "H", True),
    ("Luxor", "LXR", "", "", "M", True),
    ("Sharm El Sheikh", "SSH", "", "", "M", True),
    ("Marrakech", "RAK", "", "marrakesh", "M", True),
    ("Casablanca", "CMN", "", "", "M", False),
    ("Tunis", "TUN", "", "", "M", False),
    ("Nairobi", "NBO", "", "", "H", False),
    ("Mombasa", "MBA", "", "", "M", True),
    ("Zanzibar", "ZNZ", "", "", "M", True),
    ("Dar es Salaam", "DAR", "", "", "M", False),
    ("Kilimanjaro", "JRO", "", "arusha|moshi", "M", True),
    ("Addis Ababa", "ADD", "", "", "H", False),
    ("Johannesburg", "JNB", "", "joburg|jozi", "H", False),
    ("Cape Town", "CPT", "", "", "M", True),
    ("Durban", "DUR", "", "", "M", True),
    ("Lagos", "LOS", "", "", "M", False),
    ("Accra", "ACC", "", "", "M", False),
    ("Dakar", "DSS", "", "", "M", False),
    ("Kigali", "KGL", "", "", "M", False),
    ("Victoria Falls", "VFA", "", "", "M", True),
    ("Mauritius", "MRU", "", "port louis", "M", True),
    ("Seychelles", "SEZ", "", "mahe|victoria", "M", True),
    # South and Central Asia
    ("Kathmandu", "KTM", "", "nepal", "M", True),
    ("Colombo", "CMB", "", "sri lanka", "M", True),
    ("Male", "MLE", "", "maldives", "M", True),
    ("Dhaka", "DAC", "", "", "M", False),
    ("Karachi", "KHI", "", "", "M", False),
    ("Lahore", "LHE", "", "", "M", False),
    ("Islamabad", "ISB", "", "", "M", False),
    ("Tashkent", "TAS", "", "", "M", False),
    ("Almaty", "ALA", "", "", "M", False),
    ("Thimphu", "PBH", "", "paro|bhutan", "M", True),
    # India beyond the original ten
    ("Ahmedabad", "AMD", "", "amdavad", "M", False),
    ("Pune", "PNQ", "", "poona", "M", False),
    ("Lucknow", "LKO", "", "", "M", False),
    ("Amritsar", "ATQ", "", "", "M", True),
    ("Srinagar", "SXR", "", "kashmir", "M", True),
    ("Leh", "IXL", "", "ladakh", "M", True),
    ("Udaipur", "UDR", "", "", "M", True),
    ("Jodhpur", "JDH", "", "", "M", True),
    ("Agra", "AGR", "", "taj mahal", "M", True),
    ("Thiruvananthapuram", "TRV", "", "trivandrum", "M", True),
    ("Port Blair", "IXZ", "", "andaman", "M", True),
    ("Bhubaneswar", "BBI", "", "", "M", False),
    ("Guwahati", "GAU", "", "", "M", False),
    ("Chandigarh", "IXC", "", "", "M", False),
    ("Indore", "IDR", "", "", "M", False),
    ("Coimbatore", "CJB", "", "", "M", False),
    ("Mangaluru", "IXE", "", "mangalore", "M", False),
    ("Bagdogra", "IXB", "", "darjeeling|siliguri", "M", True),
    ("Dehradun", "DED", "", "rishikesh|mussoorie", "M", True),
    ("Patna", "PAT", "", "", "M", False),
    ("Nagpur", "NAG", "", "", "M", False),
    ("Visakhapatnam", "VTZ", "", "vizag", "M", False),
    ("Madurai", "IXM", "", "", "M", True),
    ("Raipur", "RPR", "", "", "M", False),
    ("Bhopal", "BHO", "", "", "M", False),
    ("Ranchi", "IXR", "", "", "M", False),
    ("Imphal", "IMF", "", "", "M", False),
    # East and Southeast Asia
    ("Singapore", "SIN", "", "", "H", True),
    ("Hong Kong", "HKG", "", "", "H", False),
    ("Tokyo", "HND", "NRT", "", "H", False),
    ("Osaka", "KIX", "ITM", "", "H", True),
    ("Sapporo", "CTS", "", "hokkaido", "M", True),
    ("Fukuoka", "FUK", "", "", "M", False),
    ("Okinawa", "OKA", "", "naha", "M", True),
    ("Seoul", "ICN", "GMP", "", "H", False),
    ("Busan", "PUS", "", "pusan", "M", True),
    ("Jeju", "CJU", "", "", "M", True),
    ("Beijing", "PEK", "PKX", "peking", "H", False),
    ("Shanghai", "PVG", "SHA", "", "H", False),
    ("Guangzhou", "CAN", "", "canton", "H", False),
    ("Shenzhen", "SZX", "", "", "M", False),
    ("Chengdu", "TFU", "CTU", "", "M", False),
    ("Xi'an", "XIY", "", "xian", "M", True),
    ("Macau", "MFM", "", "macao", "M", True),
    ("Taipei", "TPE", "TSA", "", "H", False),
    ("Bangkok", "BKK", "DMK", "krung thep", "H", True),
    ("Phuket", "HKT", "", "", "M", True),
    ("Chiang Mai", "CNX", "", "", "M", True),
    ("Krabi", "KBV", "", "", "M", True),
    ("Koh Samui", "USM", "", "samui", "M", True),
    ("Kuala Lumpur", "KUL", "", "kl", "H", False),
    ("Penang", "PEN", "", "george town", "M", True),
    ("Langkawi", "LGK", "", "", "M", True),
    ("Kota Kinabalu", "BKI", "", "sabah", "M", True),
    ("Jakarta", "CGK", "HLP", "", "H", False),
    ("Bali", "DPS", "", "denpasar|ubud", "M", True),
    ("Yogyakarta", "YIA", "JOG", "jogja", "M", True),
    ("Manila", "MNL", "", "", "H", False),
    ("Cebu", "CEB", "", "", "M", True),
    ("Ho Chi Minh City", "SGN", "", "saigon|hcmc", "H", False),
    ("Hanoi", "HAN", "", "", "M", True),
    ("Da Nang", "DAD", "", "hoi an", "M", True),
    ("Phnom Penh", "PNH", "KTI", "", "M", False),
    ("Siem Reap", "SAI", "REP", "angkor", "M", True),
    ("Vientiane", "VTE", "", "", "M", False),
    ("Luang Prabang", "LPQ", "", "", "M", True),
    ("Yangon", "RGN", "", "rangoon", "M", False),
    ("Brunei", "BWN", "", "bandar seri begawan", "M", False),
    ("Ulaanbaatar", "UBN", "ULN", "ulan bator", "M", False),
    # Oceania
    ("Sydney", "SYD", "", "", "H", True),
    ("Melbourne", "MEL", "", "", "H", False),
    ("Brisbane", "BNE", "", "", "M", False),
    ("Perth", "PER", "", "", "M", False),
    ("Adelaide", "ADL", "", "", "M", False),
    ("Cairns", "CNS", "", "great barrier reef", "M", True),
    ("Gold Coast", "OOL", "", "", "M", True),
    ("Auckland", "AKL", "", "", "H", False),
    ("Queenstown", "ZQN", "", "", "M", True),
    ("Christchurch", "CHC", "", "", "M", False),
    ("Fiji", "NAN", "", "nadi", "M", True),
    ("Tahiti", "PPT", "", "papeete|bora bora", "M", True),
    # Americas
    ("New York", "JFK", "EWR LGA", "nyc|new york city|manhattan", "H", False),
    ("Los Angeles", "LAX", "", "la", "H", False),
    ("San Francisco", "SFO", "OAK SJC", "sf|bay area", "H", False),
    ("Chicago", "ORD", "MDW", "", "H", False),
    ("Atlanta", "ATL", "", "", "H", False),
    ("Dallas", "DFW", "DAL", "", "H", False),
    ("Houston", "IAH", "HOU", "", "M", False),
    ("Miami", "MIA", "FLL", "", "H", True),
    ("Orlando", "MCO", "", "disney world", "M", True),
    ("Las Vegas", "LAS", "", "vegas", "M", True),
    ("Seattle", "SEA", "", "", "M", False),
    ("Boston", "BOS", "", "", "M", False),
    ("Washington", "IAD", "DCA BWI", "washington dc|dc", "H", False),
    ("Denver", "DEN", "", "", "M", False),
    ("Phoenix", "PHX", "", "", "M", False),
    ("San Diego", "SAN", "", "", "M", True),
    ("Honolulu", "HNL", "", "hawaii oahu", "M", True),
    ("New Orleans", "MSY", "", "", "M", True),
    ("Philadelphia", "PHL", "", "", "M", False),
    ("Toronto", "YYZ", "YTZ", "", "H", False),
    ("Vancouver", "YVR", "", "", "M", True),
    ("Montreal", "YUL", "", "montréal", "M", False),
    ("Calgary", "YYC", "", "banff", "M", True),
    ("Mexico City", "MEX", "NLU", "cdmx|ciudad de mexico", "H", False),
    ("Cancun", "CUN", "", "cancún|cancun|tulum|riviera maya", "M", True),
    ("Havana", "HAV", "", "la habana", "M", True),
    ("Punta Cana", "PUJ", "", "", "M", True),
    ("San Juan", "SJU", "", "puerto rico", "M", True),
    ("Montego Bay", "MBJ", "", "jamaica", "M", True),
    ("Nassau", "NAS", "", "bahamas", "M", True),
    ("Panama City", "PTY", "", "panama", "H", False),
    ("San Jose (Costa Rica)", "SJO", "", "costa rica", "M", True),
    ("Bogota", "BOG", "", "bogotá", "H", False),
    ("Cartagena", "CTG", "", "", "M", True),
    ("Medellin", "MDE", "", "medellín", "M", False),
    ("Lima", "LIM", "", "", "H", False),
    ("Cusco", "CUZ", "", "cuzco|machu picchu", "M", True),
    ("Quito", "UIO", "", "", "M", False),
    ("Santiago", "SCL", "", "santiago de chile", "H", False),
    ("Buenos Aires", "EZE", "AEP", "", "H", False),
    ("Sao Paulo", "GRU", "CGH VCP", "são paulo", "H", False),
    ("Rio de Janeiro", "GIG", "SDU", "rio", "H", True),
    ("Salvador", "SSA", "", "bahia", "M", True),
    ("Montevideo", "MVD", "", "", "M", False),
    ("La Paz", "LPB", "", "", "M", False),
    ("Asuncion", "ASU", "", "asunción", "M", False),
    ("Caracas", "CCS", "", "", "M", False),
]


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    r = 6371.0
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--airports", required=True)
    ap.add_argument("--countries", required=True)
    ap.add_argument("--target", type=int, default=520)
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[1]
                                        / "src" / "receipts" / "data" / "places.csv"))
    args = ap.parse_args(argv)

    from timezonefinder import TimezoneFinder

    tf = TimezoneFinder()
    countries = {r["code"]: r["name"] for r in csv.DictReader(open(args.countries, encoding="utf-8"))}
    airports = list(csv.DictReader(open(args.airports, encoding="utf-8")))
    by_iata = {}
    for a in airports:
        code = a["iata_code"].strip().upper()
        if len(code) == 3 and a["type"] in ("large_airport", "medium_airport", "small_airport"):
            # Prefer the larger airport if a code repeats.
            rank = {"large_airport": 0, "medium_airport": 1, "small_airport": 2}[a["type"]]
            if code not in by_iata or rank < by_iata[code][0]:
                by_iata[code] = (rank, a)
    by_iata = {k: v[1] for k, v in by_iata.items()}

    out: list[dict[str, str]] = []
    used_airports: set[str] = set()
    used_names: set[tuple[str, str]] = set()
    points: list[tuple[str, tuple[float, float]]] = []

    def add(code: str, name: str, extra: list[str], aliases: list[str], tier: str,
            leisure: bool) -> None:
        a = by_iata[code]
        lat, lon = float(a["latitude_deg"]), float(a["longitude_deg"])
        cc = a["iso_country"]
        tz = tf.timezone_at(lng=lon, lat=lat) or tf.closest_timezone_at(lng=lon, lat=lat)
        if not tz:
            raise SystemExit(f"no time zone for {code}")
        ports = [code] + [x for x in extra if x in by_iata]
        out.append({
            "code": code, "name": name, "country": countries.get(cc, cc), "country_code": cc,
            "lat": f"{lat:.4f}", "lon": f"{lon:.4f}", "tz": tz, "tier": tier,
            "leisure": "1" if leisure else "0", "airports": " ".join(ports),
            "aliases": "|".join(sorted({x.strip() for x in aliases if x.strip()})),
        })
        used_airports.update(ports)
        used_names.add((name.lower(), cc))
        points.append((cc, (lat, lon)))

    missing = []
    for code in sorted(LEGACY):
        if code not in by_iata:
            missing.append(code)
            continue
        add(code, LEGACY_NAME[code], [], [], LEGACY_TIER[code], code in LEGACY_LEISURE)
    for name, code, extra, aliases, tier, leisure in CURATED:
        if code not in by_iata:
            missing.append(code)
            continue
        add(code, name, extra.split(), aliases.split("|"), "hub" if tier == "H" else "major",
            leisure)
    if missing:
        print("not in OurAirports (skipped):", " ".join(missing), file=sys.stderr)

    # Fill: one large scheduled airport per country in turn, skipping second airports.
    pool: dict[str, list[dict[str, str]]] = defaultdict(list)
    for a in sorted(airports, key=lambda a: (a["iso_country"], int(a["id"]))):
        code = a["iata_code"].strip().upper()
        if (a["type"] == "large_airport" and a["scheduled_service"] == "yes" and len(code) == 3
                and a["municipality"].strip() and code not in used_airports):
            pool[a["iso_country"]].append(a)
    while len(out) < args.target and any(pool.values()):
        for cc in sorted(pool):
            if len(out) >= args.target:
                break
            while pool[cc]:
                a = pool[cc].pop(0)
                pos = (float(a["latitude_deg"]), float(a["longitude_deg"]))
                name = a["municipality"].split("(")[0].split(",")[0].strip()
                if (name.lower(), cc) in used_names or any(
                        c == cc and km(p, pos) < 40 for c, p in points):
                    continue
                add(a["iata_code"].strip().upper(), name, [], [], "regional", False)
                break

    out.sort(key=lambda r: r["code"])
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(out)
    print(f"{len(out)} cities in {len({r['country_code'] for r in out})} countries -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
