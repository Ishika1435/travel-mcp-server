"""Real places for the sample tours (D54).

The PLACES below are real, well-known landmarks, museums, markets and neighbourhoods. The
tours built on them (their times, prices, group sizes and availability) are synthetic sample
data, and every result says so. Cities not listed here get generic tours named after the city
and no invented neighbourhood names.

Each entry: city code -> (neighbourhoods, [(tour name, kind), ...]). `kind` sets the
category, typical duration, base price (rupees, before the city's cost factor) and start
times; see KINDS.
"""

from __future__ import annotations

from datetime import time

# kind: (category, minutes, base rupees, start times)
KINDS: dict[str, tuple[str, int, int, tuple[time, ...]]] = {
    "museum": ("culture", 150, 1400, (time(10, 0), time(14, 0))),
    "landmark": ("heritage", 120, 1600, (time(9, 0), time(15, 0))),
    "walk": ("heritage", 150, 1200, (time(9, 30),)),
    "food": ("food", 180, 1800, (time(18, 0),)),
    "cruise": ("nature", 90, 2200, (time(17, 0),)),
    "show": ("culture", 120, 2000, (time(19, 30),)),
    "market": ("shopping", 120, 900, (time(10, 30),)),
    "daytrip": ("adventure", 480, 3800, (time(8, 0),)),
    "nature": ("nature", 180, 1500, (time(7, 30),)),
    "adventure": ("adventure", 240, 3000, (time(8, 30),)),
}

PLACES: dict[str, tuple[tuple[str, ...], tuple[tuple[str, str], ...]]] = {
    "CDG": (("Le Marais", "Saint-Germain-des-Prés", "Montmartre", "Latin Quarter", "Opéra"), (
        ("Louvre Museum highlights visit", "museum"), ("Eiffel Tower summit visit", "landmark"),
        ("Musée d'Orsay guided visit", "museum"), ("Montmartre and Sacré-Cœur walk", "walk"),
        ("Seine river evening cruise", "cruise"), ("Le Marais food tasting walk", "food"),
        ("Galeries Lafayette and Boulevard Haussmann shopping", "market"),
        ("Palace of Versailles day trip", "daytrip"))),
    "LHR": (("Covent Garden", "South Bank", "Kensington", "Shoreditch", "Westminster"), (
        ("British Museum highlights visit", "museum"), ("Tower of London and Crown Jewels", "landmark"),
        ("Westminster Abbey and Big Ben walk", "walk"), ("Thames sunset cruise", "cruise"),
        ("Borough Market food tasting", "food"), ("West End musical evening", "show"),
        ("Oxford Street and Covent Garden shopping", "market"),
        ("Stonehenge and Bath day trip", "daytrip"))),
    "DXB": (("Downtown Dubai", "Dubai Marina", "Deira", "Jumeirah", "Al Fahidi"), (
        ("Burj Khalifa At the Top visit", "landmark"), ("Desert safari with dune bashing", "adventure"),
        ("Dubai Creek abra ride and spice souk", "walk"), ("Dubai Marina dhow dinner cruise", "cruise"),
        ("Museum of the Future visit", "museum"), ("Dubai Mall and Gold Souk shopping", "market"),
        ("Al Fahidi historic district food walk", "food"))),
    "SIN": (("Marina Bay", "Chinatown", "Little India", "Sentosa", "Orchard"), (
        ("Gardens by the Bay and Supertree Grove", "nature"), ("Marina Bay Sands SkyPark visit", "landmark"),
        ("Hawker centre food trail", "food"), ("Singapore Zoo morning visit", "nature"),
        ("Chinatown and Little India heritage walk", "walk"), ("Sentosa island adventure day", "adventure"),
        ("Orchard Road shopping walk", "market"), ("Singapore River bumboat cruise", "cruise"))),
    "BKK": (("Sukhumvit", "Silom", "Rattanakosin", "Chinatown (Yaowarat)", "Riverside"), (
        ("Grand Palace and Wat Phra Kaew visit", "landmark"), ("Wat Arun and Wat Pho temple walk", "walk"),
        ("Yaowarat street food tour", "food"), ("Chao Phraya river dinner cruise", "cruise"),
        ("Chatuchak Weekend Market shopping", "market"),
        ("Damnoen Saduak floating market day trip", "daytrip"),
        ("Ayutthaya ancient capital day trip", "daytrip"))),
    "HND": (("Shinjuku", "Shibuya", "Asakusa", "Ginza", "Roppongi"), (
        ("Senso-ji and Asakusa walk", "walk"), ("Meiji Shrine and Harajuku walk", "walk"),
        ("Tsukiji Outer Market food tour", "food"), ("Tokyo Skytree visit", "landmark"),
        ("teamLab digital art museum visit", "museum"), ("Shibuya and Shinjuku night tour", "show"),
        ("Ginza shopping walk", "market"), ("Mount Fuji and Hakone day trip", "daytrip"))),
    "JFK": (("Midtown Manhattan", "Greenwich Village", "SoHo", "Brooklyn", "Upper West Side"), (
        ("Statue of Liberty and Ellis Island visit", "landmark"),
        ("Metropolitan Museum of Art highlights", "museum"), ("Central Park walking tour", "nature"),
        ("Empire State Building observatory", "landmark"), ("Broadway show evening", "show"),
        ("Brooklyn Bridge and DUMBO walk", "walk"), ("Chelsea Market food tour", "food"),
        ("Fifth Avenue shopping walk", "market"))),
    "SYD": (("Circular Quay", "The Rocks", "Darling Harbour", "Bondi", "Surry Hills"), (
        ("Sydney Opera House guided tour", "landmark"), ("Sydney Harbour Bridge climb", "adventure"),
        ("Bondi to Coogee coastal walk", "nature"), ("Sydney Harbour sunset cruise", "cruise"),
        ("The Rocks historic walk", "walk"), ("Blue Mountains day trip", "daytrip"),
        ("Queen Victoria Building shopping", "market"))),
    "FCO": (("Centro Storico", "Trastevere", "Monti", "Prati", "Testaccio"), (
        ("Colosseum and Roman Forum visit", "landmark"), ("Vatican Museums and Sistine Chapel", "museum"),
        ("St Peter's Basilica visit", "landmark"), ("Trevi Fountain and Pantheon walk", "walk"),
        ("Trastevere food tour", "food"), ("Via del Corso shopping walk", "market"),
        ("Pompeii day trip", "daytrip"))),
    "BCN": (("Gothic Quarter", "El Born", "Eixample", "Gràcia", "Barceloneta"), (
        ("Sagrada Família guided visit", "landmark"), ("Park Güell visit", "landmark"),
        ("Gothic Quarter walking tour", "walk"), ("La Boqueria market tapas tour", "food"),
        ("Casa Batlló visit", "museum"), ("Flamenco show evening", "show"),
        ("Passeig de Gràcia shopping walk", "market"), ("Montserrat day trip", "daytrip"))),
    "IST": (("Sultanahmet", "Beyoğlu", "Karaköy", "Kadıköy", "Beşiktaş"), (
        ("Hagia Sophia and Blue Mosque visit", "landmark"), ("Topkapı Palace visit", "museum"),
        ("Grand Bazaar shopping walk", "market"), ("Bosphorus sunset cruise", "cruise"),
        ("Kadıköy food tour", "food"), ("Basilica Cistern visit", "landmark"),
        ("Spice Bazaar and Galata walk", "walk"))),
    "DPS": (("Seminyak", "Ubud", "Kuta", "Uluwatu", "Sanur"), (
        ("Ubud rice terraces and Monkey Forest", "nature"), ("Uluwatu Temple and Kecak dance", "show"),
        ("Tanah Lot sunset visit", "landmark"), ("Mount Batur sunrise trek", "adventure"),
        ("Balinese cooking class in Ubud", "food"), ("Ubud Art Market shopping", "market"),
        ("Nusa Penida snorkelling day trip", "daytrip"))),
    "KUL": (("Bukit Bintang", "KLCC", "Chinatown", "Bangsar", "Kampung Baru"), (
        ("Petronas Twin Towers skybridge visit", "landmark"), ("Batu Caves visit", "landmark"),
        ("Jalan Alor street food tour", "food"), ("Islamic Arts Museum visit", "museum"),
        ("Central Market and Petaling Street shopping", "market"),
        ("Malacca heritage day trip", "daytrip"))),
    "HKG": (("Central", "Tsim Sha Tsui", "Mong Kok", "Sheung Wan", "Causeway Bay"), (
        ("Victoria Peak tram and view", "landmark"), ("Star Ferry and Symphony of Lights", "cruise"),
        ("Dim sum food tour", "food"), ("Tian Tan Buddha and Ngong Ping 360", "daytrip"),
        ("Temple Street Night Market shopping", "market"), ("Man Mo Temple and Sheung Wan walk", "walk"),
        ("M+ museum visit", "museum"))),
    "ICN": (("Myeongdong", "Insadong", "Hongdae", "Gangnam", "Itaewon"), (
        ("Gyeongbokgung Palace visit", "landmark"), ("Bukchon Hanok Village walk", "walk"),
        ("Gwangjang Market food tour", "food"), ("N Seoul Tower visit", "landmark"),
        ("Myeongdong shopping walk", "market"), ("DMZ day trip", "daytrip"),
        ("National Museum of Korea visit", "museum"))),
    "AMS": (("Jordaan", "De Pijp", "Canal Belt", "Museumplein", "Oud-West"), (
        ("Rijksmuseum highlights visit", "museum"), ("Van Gogh Museum visit", "museum"),
        ("Anne Frank House visit", "museum"), ("Canal cruise", "cruise"),
        ("Jordaan and canal belt walk", "walk"), ("Albert Cuyp Market food tour", "food"),
        ("Zaanse Schans windmills day trip", "daytrip"))),
    "BER": (("Mitte", "Kreuzberg", "Prenzlauer Berg", "Charlottenburg", "Friedrichshain"), (
        ("Brandenburg Gate and Reichstag walk", "walk"), ("Museum Island visit", "museum"),
        ("Berlin Wall Memorial and East Side Gallery", "landmark"), ("Kreuzberg food tour", "food"),
        ("Spree river cruise", "cruise"), ("Kurfürstendamm shopping walk", "market"),
        ("Potsdam palaces day trip", "daytrip"))),
    "MAD": (("Sol", "La Latina", "Malasaña", "Salamanca", "Retiro"), (
        ("Prado Museum highlights", "museum"), ("Royal Palace of Madrid visit", "landmark"),
        ("Retiro Park walk", "nature"), ("La Latina tapas tour", "food"),
        ("Flamenco show evening", "show"), ("El Rastro market shopping", "market"),
        ("Toledo day trip", "daytrip"))),
    "LIS": (("Alfama", "Baixa", "Chiado", "Bairro Alto", "Belém"), (
        ("Belém Tower and Jerónimos Monastery", "landmark"), ("Alfama and tram 28 walk", "walk"),
        ("Pastéis and petiscos food tour", "food"), ("Fado evening in Alfama", "show"),
        ("Tagus river sunset cruise", "cruise"), ("Sintra palaces day trip", "daytrip"),
        ("LX Factory and Chiado shopping", "market"))),
    "PRG": (("Old Town", "Malá Strana", "Vinohrady", "New Town", "Hradčany"), (
        ("Prague Castle and St Vitus Cathedral", "landmark"), ("Charles Bridge and Old Town walk", "walk"),
        ("Old Town Square astronomical clock visit", "landmark"), ("Czech food and beer tour", "food"),
        ("Vltava river cruise", "cruise"), ("Český Krumlov day trip", "daytrip"))),
    "VIE": (("Innere Stadt", "Leopoldstadt", "Neubau", "Wieden", "Mariahilf"), (
        ("Schönbrunn Palace visit", "landmark"), ("Belvedere and Klimt's The Kiss", "museum"),
        ("Hofburg and Ringstrasse walk", "walk"), ("Naschmarkt food tour", "food"),
        ("Vienna State Opera evening", "show"), ("Wachau valley day trip", "daytrip"))),
    "ZRH": (("Altstadt", "Niederdorf", "Seefeld", "Zürich West", "Enge"), (
        ("Old Town and Bahnhofstrasse walk", "walk"), ("Lake Zurich cruise", "cruise"),
        ("Swiss National Museum visit", "museum"), ("Swiss chocolate and cheese tasting", "food"),
        ("Mount Titlis day trip", "daytrip"), ("Rhine Falls day trip", "daytrip"))),
    "LAX": (("Hollywood", "Santa Monica", "Downtown LA", "Venice Beach", "Beverly Hills"), (
        ("Hollywood Walk of Fame and Griffith Observatory", "landmark"),
        ("Getty Center visit", "museum"), ("Santa Monica and Venice Beach bike ride", "adventure"),
        ("Grand Central Market food tour", "food"), ("Rodeo Drive shopping walk", "market"),
        ("Universal Studios Hollywood day", "daytrip"))),
    "SFO": (("Fisherman's Wharf", "Union Square", "Mission District", "North Beach", "Chinatown"), (
        ("Golden Gate Bridge walk", "landmark"), ("Alcatraz Island visit", "landmark"),
        ("Cable car and Chinatown walk", "walk"), ("Mission District food tour", "food"),
        ("San Francisco Bay cruise", "cruise"), ("Napa Valley day trip", "daytrip"))),
    "CAI": (("Downtown", "Zamalek", "Islamic Cairo", "Giza", "Coptic Cairo"), (
        ("Pyramids of Giza and the Sphinx", "landmark"), ("Grand Egyptian Museum visit", "museum"),
        ("Khan el-Khalili bazaar walk", "market"), ("Nile felucca sunset sail", "cruise"),
        ("Islamic Cairo walking tour", "walk"), ("Egyptian street food tour", "food"),
        ("Saqqara and Memphis day trip", "daytrip"))),
    "CPT": (("V&A Waterfront", "City Bowl", "Camps Bay", "Bo-Kaap", "Green Point"), (
        ("Table Mountain cableway visit", "landmark"), ("Cape Point and Boulders Beach penguins", "daytrip"),
        ("Bo-Kaap walk and Cape Malay cooking", "food"), ("Robben Island visit", "museum"),
        ("Cape Winelands day trip", "daytrip"), ("V&A Waterfront shopping", "market"))),
    "MLE": (("Malé city", "Hulhumalé", "North Malé Atoll", "South Malé Atoll", "Maafushi"), (
        ("Snorkelling trip on a house reef", "adventure"), ("Sunset dolphin cruise", "cruise"),
        ("Sandbank picnic excursion", "nature"), ("Malé city and fish market walk", "walk"),
        ("Scuba diving discovery dive", "adventure"))),
    "KTM": (("Thamel", "Patan", "Bhaktapur", "Boudha", "Durbar Marg"), (
        ("Kathmandu Durbar Square walk", "walk"), ("Swayambhunath and Boudhanath stupas", "landmark"),
        ("Pashupatinath Temple visit", "landmark"), ("Bhaktapur heritage day trip", "daytrip"),
        ("Momo food tour in Thamel", "food"), ("Everest mountain flight", "adventure"))),
    "CMB": (("Fort", "Galle Face", "Cinnamon Gardens", "Pettah", "Mount Lavinia"), (
        ("Gangaramaya Temple and Beira Lake", "landmark"), ("Pettah market walk", "market"),
        ("Colombo street food tour", "food"), ("Galle Fort day trip", "daytrip"),
        ("National Museum of Colombo visit", "museum"))),
    "DOH": (("West Bay", "Souq Waqif", "The Pearl", "Msheireb", "Katara"), (
        ("Museum of Islamic Art visit", "museum"), ("Souq Waqif walk", "market"),
        ("Desert safari to the Inland Sea", "adventure"), ("Corniche dhow cruise", "cruise"),
        ("National Museum of Qatar visit", "museum"))),
    "AUH": (("Corniche", "Saadiyat Island", "Yas Island", "Al Maryah Island", "Downtown"), (
        ("Sheikh Zayed Grand Mosque visit", "landmark"), ("Louvre Abu Dhabi visit", "museum"),
        ("Qasr Al Watan palace visit", "landmark"), ("Yas Island theme park day", "daytrip"),
        ("Mangrove kayaking", "adventure"))),
    "HKT": (("Patong", "Phuket Old Town", "Kata", "Karon", "Rawai"), (
        ("Phi Phi Islands boat trip", "daytrip"), ("Phang Nga Bay and James Bond Island", "daytrip"),
        ("Big Buddha and Wat Chalong visit", "landmark"), ("Phuket Old Town food walk", "food"),
        ("Sea kayaking in the bay", "adventure"), ("Phuket Weekend Night Market", "market"))),
    "HAN": (("Old Quarter", "Hoan Kiem", "Ba Dinh", "Tay Ho", "French Quarter"), (
        ("Old Quarter street food tour", "food"), ("Hoan Kiem Lake and Temple of Literature", "walk"),
        ("Water puppet show", "show"), ("Ha Long Bay day cruise", "daytrip"),
        ("Ho Chi Minh Mausoleum complex visit", "landmark"))),
    "SGN": (("District 1", "District 3", "Cholon", "Thao Dien", "Ben Thanh"), (
        ("War Remnants Museum visit", "museum"), ("Cu Chi Tunnels half day", "daytrip"),
        ("Saigon street food on a scooter", "food"), ("Ben Thanh Market shopping", "market"),
        ("Mekong Delta day trip", "daytrip"), ("Saigon River dinner cruise", "cruise"))),
    "YYZ": (("Downtown", "Distillery District", "Kensington Market", "Yorkville", "Harbourfront"), (
        ("CN Tower visit", "landmark"), ("Niagara Falls day trip", "daytrip"),
        ("Royal Ontario Museum visit", "museum"), ("St Lawrence Market food tour", "food"),
        ("Toronto Islands ferry and bike", "nature"), ("Distillery District walk", "walk"))),
    "VCE": (("San Marco", "Dorsoduro", "Cannaregio", "Castello", "San Polo"), (
        ("St Mark's Basilica and Doge's Palace", "landmark"), ("Gondola ride on the Grand Canal", "cruise"),
        ("Rialto Market cicchetti tour", "food"), ("Murano and Burano islands trip", "daytrip"),
        ("Gallerie dell'Accademia visit", "museum"))),
    "ATH": (("Plaka", "Monastiraki", "Kolonaki", "Koukaki", "Psyrri"), (
        ("Acropolis and Parthenon visit", "landmark"), ("Acropolis Museum visit", "museum"),
        ("Plaka and Anafiotika walk", "walk"), ("Greek food tour in Psyrri", "food"),
        ("Cape Sounion sunset trip", "daytrip"), ("Monastiraki flea market", "market"))),
    "MRU": (("Grand Baie", "Port Louis", "Flic en Flac", "Le Morne", "Belle Mare"), (
        ("Île aux Cerfs catamaran trip", "cruise"), ("Black River Gorges nature walk", "nature"),
        ("Port Louis Central Market walk", "market"), ("Chamarel Seven Coloured Earth", "landmark"),
        ("Snorkelling at Blue Bay Marine Park", "adventure"))),
    "KIX": (("Namba", "Umeda", "Shinsekai", "Tennoji", "Kita"), (
        ("Osaka Castle visit", "landmark"), ("Dotonbori street food tour", "food"),
        ("Kyoto temples day trip", "daytrip"), ("Nara deer park and Todai-ji", "daytrip"),
        ("Kuromon Market food walk", "market"), ("Umeda Sky Building view", "landmark"))),
    "MEL": (("CBD", "Fitzroy", "St Kilda", "Southbank", "Carlton"), (
        ("Melbourne laneways and street art walk", "walk"), ("Queen Victoria Market food tour", "food"),
        ("Great Ocean Road day trip", "daytrip"), ("National Gallery of Victoria visit", "museum"),
        ("Phillip Island penguin parade", "daytrip"))),
    "EDI": (("Old Town", "New Town", "Leith", "Stockbridge", "Grassmarket"), (
        ("Edinburgh Castle visit", "landmark"), ("Royal Mile walking tour", "walk"),
        ("Arthur's Seat hike", "nature"), ("Scotch whisky tasting", "food"),
        ("Scottish Highlands and Loch Ness day trip", "daytrip"))),
    "FLR": (("Duomo", "Oltrarno", "Santa Croce", "San Lorenzo", "Santa Maria Novella"), (
        ("Uffizi Gallery highlights", "museum"), ("Accademia and Michelangelo's David", "museum"),
        ("Duomo and Brunelleschi's dome climb", "landmark"), ("Mercato Centrale food tour", "food"),
        ("Tuscany and Chianti day trip", "daytrip"), ("Ponte Vecchio and Oltrarno walk", "walk"))),
    "BUD": (("District V", "Jewish Quarter", "Castle District", "Andrássy", "Újlipótváros"), (
        ("Buda Castle and Fisherman's Bastion", "landmark"), ("Széchenyi thermal baths", "nature"),
        ("Danube evening cruise", "cruise"), ("Great Market Hall food tour", "food"),
        ("Hungarian Parliament visit", "landmark"))),
    "RAK": (("Medina", "Gueliz", "Hivernage", "Kasbah", "Palmeraie"), (
        ("Jemaa el-Fnaa and souks walk", "market"), ("Majorelle Garden visit", "nature"),
        ("Bahia Palace visit", "landmark"), ("Moroccan cooking class", "food"),
        ("Atlas Mountains day trip", "daytrip"), ("Agafay desert camel ride", "adventure"))),
    "EZE": (("Palermo", "San Telmo", "Recoleta", "La Boca", "Puerto Madero"), (
        ("Recoleta Cemetery visit", "landmark"), ("La Boca and Caminito walk", "walk"),
        ("Tango show evening", "show"), ("Asado and Malbec food tour", "food"),
        ("San Telmo Sunday market", "market"))),
    "GIG": (("Copacabana", "Ipanema", "Santa Teresa", "Lapa", "Leblon"), (
        ("Christ the Redeemer visit", "landmark"), ("Sugarloaf Mountain cable car", "landmark"),
        ("Selarón Steps and Lapa walk", "walk"), ("Tijuca Forest hike", "nature"),
        ("Copacabana beach food walk", "food"))),
    "PNQ": (("Koregaon Park", "Deccan", "Shivajinagar", "Camp", "Kalyani Nagar"), (
        ("Shaniwar Wada and old Pune walk", "walk"), ("Aga Khan Palace visit", "landmark"),
        ("Pune misal and street food trail", "food"), ("Sinhagad Fort trek", "adventure"),
        ("Laxmi Road shopping walk", "market"))),
    "AGR": (("Taj Ganj", "Sadar Bazaar", "Fatehabad Road", "Civil Lines", "Kinari Bazaar"), (
        ("Taj Mahal sunrise visit", "landmark"), ("Agra Fort visit", "landmark"),
        ("Mehtab Bagh sunset view", "nature"), ("Fatehpur Sikri half-day trip", "daytrip"),
        ("Agra petha and chaat food walk", "food"))),
    "UDR": (("Lake Pichola", "Old City", "Fateh Sagar", "Hathi Pol", "Ambamata"), (
        ("City Palace Udaipur visit", "landmark"), ("Lake Pichola sunset boat ride", "cruise"),
        ("Bagore ki Haveli folk dance evening", "show"), ("Saheliyon ki Bari garden walk", "nature"),
        ("Hathi Pol bazaar shopping", "market"))),
    "ATQ": (("Golden Temple area", "Ranjit Avenue", "Lawrence Road", "Hall Bazaar", "Katra Jaimal Singh"), (
        ("Golden Temple visit", "landmark"), ("Wagah border ceremony trip", "daytrip"),
        ("Jallianwala Bagh visit", "landmark"), ("Amritsari kulcha food walk", "food"),
        ("Hall Bazaar shopping walk", "market"))),
}


def known(code: str) -> bool:
    return code in PLACES


def neighbourhoods(code: str) -> tuple[str, ...]:
    return PLACES[code][0] if code in PLACES else ()


def tours(code: str) -> list[tuple[str, str, int, int, tuple[time, ...]]]:
    """(name, category, minutes, base rupees, start times) for a curated city."""
    out = []
    for name, kind in PLACES.get(code, ((), ()))[1]:
        cat, minutes, base, starts = KINDS[kind]
        out.append((name, cat, minutes, base, starts))
    return out
