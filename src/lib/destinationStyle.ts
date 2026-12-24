/**
 * Luggage-tag color is the destination country, not the city.
 * Seoul and Busan share Korea; Tokyo, Osaka, Nagoya, Fukuoka and
 * Sapporo share Japan. Add a country to COUNTRY_COLORS, then point
 * AIRPORT_COUNTRY (or the deal's country field) at it.
 *
 * The accent is the stub. readableInk() picks black or white so the
 * stub label stays at least 4.5:1 on that accent. The fare number
 * stays emerald in every country — it is not this accent.
 */

export interface CountryColor {
  /** ISO-like key, or null when the CompareTiger blue fallback is used. */
  country: string | null;
  label: string;
  accent: string;
  ink: '#000000' | '#ffffff';
}

export const FALLBACK_ACCENT = '#2563EB';

export const COUNTRY_COLORS = {
  JP: { label: '日本', accent: '#4338CA' },
  KR: { label: '韓國', accent: '#0284C7' },
  TW: { label: '台灣', accent: '#0F766E' },
  CN: { label: '中國', accent: '#DC2626' },
  TH: { label: '泰國', accent: '#CA8A04' },
  VN: { label: '越南', accent: '#9A3412' },
  SG: { label: '新加坡', accent: '#DB2777' },
  MY: { label: '馬來西亞', accent: '#0891B2' },
  ID: { label: '印尼', accent: '#C026D3' },
  PH: { label: '菲律賓', accent: '#14B8A6' },
  MM: { label: '緬甸', accent: '#701A3A' },
  IN: { label: '印度', accent: '#6D28D9' },
  LK: { label: '斯里蘭卡', accent: '#3F6212' },
  AU: { label: '澳洲', accent: '#C2410C' },
  NZ: { label: '紐西蘭', accent: '#047857' },
  GB: { label: '英國', accent: '#1E3A5F' },
  FR: { label: '法國', accent: '#6B21A8' },
  IT: { label: '意大利', accent: '#7C2D12' },
  ES: { label: '西班牙', accent: '#E11D48' },
  DE: { label: '德國', accent: '#3F4C6B' },
  NL: { label: '荷蘭', accent: '#EA580C' },
  AE: { label: '阿聯酋', accent: '#92400E' },
  QA: { label: '卡塔爾', accent: '#6B1528' },
  US: { label: '美國', accent: '#1D4ED8' },
  CA: { label: '加拿大', accent: '#BE123C' },
  EG: { label: '埃及', accent: '#A68B2C' },
  ZA: { label: '南非', accent: '#9D174D' },
} as const;

export type CountryCode = keyof typeof COUNTRY_COLORS;

/**
 * Current live destinations, plus same-country airports the scanner
 * already publishes (Haneda with Narita, Jeju with Seoul, Clark with
 * Manila, and so on). SZX is both an origin and a China destination.
 */
export const AIRPORT_COUNTRY: Record<string, CountryCode> = {
  NRT: 'JP', KIX: 'JP', NGO: 'JP', FUK: 'JP', CTS: 'JP',
  HND: 'JP', HIJ: 'JP', TAK: 'JP', KMQ: 'JP', SDJ: 'JP', ISG: 'JP',
  ICN: 'KR', PUS: 'KR', CJU: 'KR', TAE: 'KR',
  TPE: 'TW', KHH: 'TW', RMQ: 'TW',
  PVG: 'CN', PEK: 'CN', PKX: 'CN', XIY: 'CN', CAN: 'CN', CTU: 'CN', SZX: 'CN',
  SYX: 'CN', YIW: 'CN', NGB: 'CN', CZX: 'CN', WUX: 'CN',
  BKK: 'TH', HKT: 'TH', CNX: 'TH',
  HAN: 'VN', SGN: 'VN', PQC: 'VN', DAD: 'VN',
  SIN: 'SG',
  KUL: 'MY', PEN: 'MY', BKI: 'MY', SZB: 'MY',
  DPS: 'ID', CGK: 'ID',
  MNL: 'PH', CRK: 'PH',
  RGN: 'MM',
  DEL: 'IN', BOM: 'IN',
  CMB: 'LK',
  MEL: 'AU', SYD: 'AU',
  AKL: 'NZ',
  LHR: 'GB',
  CDG: 'FR',
  FCO: 'IT',
  MAD: 'ES', BCN: 'ES',
  FRA: 'DE',
  AMS: 'NL',
  DXB: 'AE',
  DOH: 'QA',
  LAX: 'US', SFO: 'US', SEA: 'US', ORD: 'US', JFK: 'US',
  YVR: 'CA',
  CAI: 'EG',
  JNB: 'ZA',
};

const COUNTRY_ALIASES: Record<string, CountryCode> = {
  jp: 'JP', japan: 'JP', '日本': 'JP',
  kr: 'KR', korea: 'KR', 'south korea': 'KR', '韓國': 'KR', '韩国': 'KR',
  tw: 'TW', taiwan: 'TW', '台灣': 'TW', '台湾': 'TW',
  cn: 'CN', china: 'CN', '中國': 'CN', '中国': 'CN',
  th: 'TH', thailand: 'TH', '泰國': 'TH', '泰国': 'TH',
  vn: 'VN', vietnam: 'VN', '越南': 'VN',
  sg: 'SG', singapore: 'SG', '新加坡': 'SG',
  my: 'MY', malaysia: 'MY', '馬來西亞': 'MY', '马来西亚': 'MY',
  id: 'ID', indonesia: 'ID', '印尼': 'ID', '印度尼西亞': 'ID',
  ph: 'PH', philippines: 'PH', '菲律賓': 'PH', '菲律宾': 'PH',
  mm: 'MM', myanmar: 'MM', '緬甸': 'MM', '缅甸': 'MM',
  in: 'IN', india: 'IN', '印度': 'IN',
  lk: 'LK', 'sri lanka': 'LK', '斯里蘭卡': 'LK',
  au: 'AU', australia: 'AU', '澳洲': 'AU',
  nz: 'NZ', 'new zealand': 'NZ', '紐西蘭': 'NZ', '纽西兰': 'NZ',
  gb: 'GB', uk: 'GB', 'united kingdom': 'GB', '英國': 'GB', '英国': 'GB',
  fr: 'FR', france: 'FR', '法國': 'FR', '法国': 'FR',
  it: 'IT', italy: 'IT', '意大利': 'IT', '義大利': 'IT',
  es: 'ES', spain: 'ES', '西班牙': 'ES',
  de: 'DE', germany: 'DE', '德國': 'DE', '德国': 'DE',
  nl: 'NL', netherlands: 'NL', '荷蘭': 'NL', '荷兰': 'NL',
  ae: 'AE', uae: 'AE', '阿聯酋': 'AE', '阿联酋': 'AE',
  qa: 'QA', qatar: 'QA', '卡塔爾': 'QA', '卡塔尔': 'QA',
  us: 'US', usa: 'US', 'united states': 'US', '美國': 'US', '美国': 'US',
  ca: 'CA', canada: 'CA', '加拿大': 'CA',
  eg: 'EG', egypt: 'EG', '埃及': 'EG',
  za: 'ZA', 'south africa': 'ZA', '南非': 'ZA',
};

export interface DestinationPlace {
  en: string;
  zh: string;
  /** Airport name on the itinerary line. Same as zh when the city is the airport. */
  airport: string;
}

export const DESTINATION_PLACES: Record<string, DestinationPlace> = {
  NRT: { en: 'Tokyo', zh: '東京', airport: '成田' },
  HND: { en: 'Tokyo', zh: '東京', airport: '羽田' },
  KIX: { en: 'Osaka', zh: '大阪', airport: '關西' },
  NGO: { en: 'Nagoya', zh: '名古屋', airport: '名古屋' },
  FUK: { en: 'Fukuoka', zh: '福岡', airport: '福岡' },
  CTS: { en: 'Sapporo', zh: '札幌', airport: '札幌' },
  HIJ: { en: 'Hiroshima', zh: '廣島', airport: '廣島' },
  TAK: { en: 'Takamatsu', zh: '高松', airport: '高松' },
  KMQ: { en: 'Komatsu', zh: '小松', airport: '小松' },
  SDJ: { en: 'Sendai', zh: '仙台', airport: '仙台' },
  ISG: { en: 'Ishigaki', zh: '石垣', airport: '石垣' },
  ICN: { en: 'Seoul', zh: '首爾', airport: '仁川' },
  PUS: { en: 'Busan', zh: '釜山', airport: '釜山' },
  CJU: { en: 'Jeju', zh: '濟州', airport: '濟州' },
  TAE: { en: 'Daegu', zh: '大邱', airport: '大邱' },
  TPE: { en: 'Taipei', zh: '台北', airport: '桃園' },
  KHH: { en: 'Kaohsiung', zh: '高雄', airport: '高雄' },
  RMQ: { en: 'Taichung', zh: '台中', airport: '台中' },
  PVG: { en: 'Shanghai', zh: '上海', airport: '浦東' },
  PEK: { en: 'Beijing', zh: '北京', airport: '首都' },
  PKX: { en: 'Beijing', zh: '北京', airport: '大興' },
  XIY: { en: "Xi'an", zh: '西安', airport: '西安' },
  CAN: { en: 'Guangzhou', zh: '廣州', airport: '廣州' },
  CTU: { en: 'Chengdu', zh: '成都', airport: '成都' },
  SZX: { en: 'Shenzhen', zh: '深圳', airport: '深圳' },
  SYX: { en: 'Sanya', zh: '三亞', airport: '三亞' },
  YIW: { en: 'Yiwu', zh: '義烏', airport: '義烏' },
  NGB: { en: 'Ningbo', zh: '寧波', airport: '寧波' },
  // The scanner labels CZX as 長沙. The cover follows that published name.
  CZX: { en: 'Changsha', zh: '長沙', airport: '長沙' },
  WUX: { en: 'Wuxi', zh: '無錫', airport: '無錫' },
  BKK: { en: 'Bangkok', zh: '曼谷', airport: '曼谷' },
  HKT: { en: 'Phuket', zh: '布吉', airport: '布吉' },
  CNX: { en: 'Chiang Mai', zh: '清邁', airport: '清邁' },
  HAN: { en: 'Hanoi', zh: '河內', airport: '河內' },
  SGN: { en: 'Ho Chi Minh', zh: '胡志明', airport: '胡志明' },
  PQC: { en: 'Phu Quoc', zh: '富國島', airport: '富國島' },
  DAD: { en: 'Da Nang', zh: '峴港', airport: '峴港' },
  SIN: { en: 'Singapore', zh: '新加坡', airport: '新加坡' },
  KUL: { en: 'Kuala Lumpur', zh: '吉隆坡', airport: '吉隆坡' },
  PEN: { en: 'Penang', zh: '檳城', airport: '檳城' },
  BKI: { en: 'Kota Kinabalu', zh: '亞庇', airport: '亞庇' },
  SZB: { en: 'Kuala Lumpur', zh: '吉隆坡', airport: '吉隆坡' },
  DPS: { en: 'Bali', zh: '峇里島', airport: '峇里島' },
  CGK: { en: 'Jakarta', zh: '雅加達', airport: '雅加達' },
  MNL: { en: 'Manila', zh: '馬尼拉', airport: '馬尼拉' },
  CRK: { en: 'Clark', zh: '克拉克', airport: '克拉克' },
  RGN: { en: 'Yangon', zh: '仰光', airport: '仰光' },
  DEL: { en: 'Delhi', zh: '德里', airport: '德里' },
  BOM: { en: 'Mumbai', zh: '孟買', airport: '孟買' },
  CMB: { en: 'Colombo', zh: '科倫坡', airport: '科倫坡' },
  MEL: { en: 'Melbourne', zh: '墨爾本', airport: '墨爾本' },
  SYD: { en: 'Sydney', zh: '悉尼', airport: '悉尼' },
  AKL: { en: 'Auckland', zh: '奧克蘭', airport: '奧克蘭' },
  LHR: { en: 'London', zh: '倫敦', airport: '倫敦' },
  CDG: { en: 'Paris', zh: '巴黎', airport: '巴黎' },
  FCO: { en: 'Rome', zh: '羅馬', airport: '羅馬' },
  MAD: { en: 'Madrid', zh: '馬德里', airport: '馬德里' },
  BCN: { en: 'Barcelona', zh: '巴塞羅那', airport: '巴塞羅那' },
  FRA: { en: 'Frankfurt', zh: '法蘭克福', airport: '法蘭克福' },
  AMS: { en: 'Amsterdam', zh: '阿姆斯特丹', airport: '阿姆斯特丹' },
  DXB: { en: 'Dubai', zh: '杜拜', airport: '杜拜' },
  DOH: { en: 'Doha', zh: '多哈', airport: '多哈' },
  LAX: { en: 'Los Angeles', zh: '洛杉磯', airport: '洛杉磯' },
  SFO: { en: 'San Francisco', zh: '三藩市', airport: '三藩市' },
  SEA: { en: 'Seattle', zh: '西雅圖', airport: '西雅圖' },
  ORD: { en: 'Chicago', zh: '芝加哥', airport: '芝加哥' },
  JFK: { en: 'New York', zh: '紐約', airport: '紐約' },
  YVR: { en: 'Vancouver', zh: '溫哥華', airport: '溫哥華' },
  CAI: { en: 'Cairo', zh: '開羅', airport: '開羅' },
  JNB: { en: 'Johannesburg', zh: '約翰內斯堡', airport: '約翰內斯堡' },
};

export const ORIGIN_AIRPORTS = {
  HKG: { en: 'Hong Kong', zh: '香港', airport: '香港國際機場' },
  SZX: { en: 'Shenzhen', zh: '深圳', airport: '深圳寶安機場' },
} as const;

export type OriginCode = keyof typeof ORIGIN_AIRPORTS;

function channel(hex: string, index: number): number {
  const value = parseInt(hex.slice(1 + index * 2, 3 + index * 2), 16) / 255;
  return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
}

export function relativeLuminance(hex: string): number {
  const r = channel(hex, 0);
  const g = channel(hex, 1);
  const b = channel(hex, 2);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrastRatio(a: string, b: string): number {
  const left = relativeLuminance(a);
  const right = relativeLuminance(b);
  const lighter = Math.max(left, right);
  const darker = Math.min(left, right);
  return (lighter + 0.05) / (darker + 0.05);
}

/** Black or white, whichever is stronger on this accent. */
export function readableInk(accent: string): '#000000' | '#ffffff' {
  const onWhite = contrastRatio(accent, '#ffffff');
  const onBlack = contrastRatio(accent, '#000000');
  return onWhite >= onBlack ? '#ffffff' : '#000000';
}

function countryKey(country: string | null | undefined): CountryCode | null {
  if (!country) return null;
  const token = country.trim().toLowerCase();
  return COUNTRY_ALIASES[token] || COUNTRY_ALIASES[country.trim()] || null;
}

export function resolveDestinationColor(input: {
  code?: string | null;
  country?: string | null;
}): CountryColor {
  const fromCountry = countryKey(input.country);
  const code = (input.code || '').trim().toUpperCase();
  const fromAirport = AIRPORT_COUNTRY[code];
  const key = fromCountry || fromAirport || null;
  const palette = key ? COUNTRY_COLORS[key] : { label: '其他', accent: FALLBACK_ACCENT };
  return {
    country: key,
    label: palette.label,
    accent: palette.accent,
    ink: readableInk(palette.accent),
  };
}

export function bareCityName(name: string | null | undefined): string {
  return (name || '').replace(/\s*\([A-Za-z0-9]{3}\)\s*$/, '').trim();
}

export function destinationLockup(code: string, dealName?: string | null): {
  code: string;
  cityEn: string;
  cityZh: string;
  airportZh: string;
} {
  const iata = code.trim().toUpperCase();
  const place = DESTINATION_PLACES[iata];
  const fromDeal = bareCityName(dealName);
  return {
    code: iata,
    cityEn: place?.en || fromDeal || iata,
    cityZh: place?.zh || fromDeal || iata,
    airportZh: place?.airport || place?.zh || fromDeal || iata,
  };
}
