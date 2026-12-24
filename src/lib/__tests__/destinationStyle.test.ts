import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  AIRPORT_COUNTRY,
  COUNTRY_COLORS,
  FALLBACK_ACCENT,
  contrastRatio,
  destinationLockup,
  resolveDestinationColor,
} from '../destinationStyle.ts';

const SPEC: Record<string, readonly [string, string]> = {
  JP: ['#4338CA', 'NRT,KIX,NGO,FUK,CTS'],
  KR: ['#0284C7', 'ICN,PUS'],
  TW: ['#0F766E', 'TPE,KHH,RMQ'],
  CN: ['#DC2626', 'PVG,PEK,XIY,CAN,CTU,SZX'],
  TH: ['#CA8A04', 'BKK,HKT'],
  VN: ['#9A3412', 'HAN,SGN'],
  SG: ['#DB2777', 'SIN'],
  MY: ['#0891B2', 'KUL,PEN'],
  ID: ['#C026D3', 'DPS,CGK'],
  PH: ['#14B8A6', 'MNL'],
  MM: ['#701A3A', 'RGN'],
  IN: ['#6D28D9', 'DEL,BOM'],
  LK: ['#3F6212', 'CMB'],
  AU: ['#C2410C', 'MEL,SYD'],
  NZ: ['#047857', 'AKL'],
  GB: ['#1E3A5F', 'LHR'],
  FR: ['#6B21A8', 'CDG'],
  IT: ['#7C2D12', 'FCO'],
  ES: ['#E11D48', 'MAD,BCN'],
  DE: ['#3F4C6B', 'FRA'],
  NL: ['#EA580C', 'AMS'],
  AE: ['#92400E', 'DXB'],
  QA: ['#6B1528', 'DOH'],
  US: ['#1D4ED8', 'LAX,SFO,SEA,ORD,JFK'],
  CA: ['#BE123C', 'YVR'],
  EG: ['#A68B2C', 'CAI'],
  ZA: ['#9D174D', 'JNB'],
};

test('each country uses the reviewed accent, shared by its airports', () => {
  for (const [country, [accent, codes]] of Object.entries(SPEC)) {
    assert.equal(COUNTRY_COLORS[country as keyof typeof COUNTRY_COLORS].accent, accent);
    for (const code of codes.split(',')) {
      const color = resolveDestinationColor({ code });
      assert.equal(color.accent, accent, code);
      assert.equal(color.country, country, code);
      assert.ok(contrastRatio(color.accent, color.ink) >= 4.5, `${code} ink`);
    }
  }
});

test('same-country airports outside the short list still share the color', () => {
  assert.equal(resolveDestinationColor({ code: 'HND' }).accent, COUNTRY_COLORS.JP.accent);
  assert.equal(resolveDestinationColor({ code: 'CJU' }).accent, COUNTRY_COLORS.KR.accent);
  assert.equal(resolveDestinationColor({ code: 'PKX' }).accent, COUNTRY_COLORS.CN.accent);
  assert.equal(resolveDestinationColor({ code: 'CRK' }).accent, COUNTRY_COLORS.PH.accent);
  assert.equal(AIRPORT_COUNTRY.ICN, AIRPORT_COUNTRY.PUS);
});

test('a country field wins, and an unknown country falls through to the airport', () => {
  const named = resolveDestinationColor({ code: 'NOS', country: '日本' });
  assert.equal(named.accent, COUNTRY_COLORS.JP.accent);
  const airport = resolveDestinationColor({ code: 'ICN', country: 'not-a-country' });
  assert.equal(airport.accent, COUNTRY_COLORS.KR.accent);
  const fallback = resolveDestinationColor({ code: 'NOS' });
  assert.equal(fallback.accent, FALLBACK_ACCENT);
  assert.equal(fallback.country, null);
});

test('Seoul lockup names the city and the Incheon airport', () => {
  const lockup = destinationLockup('icn', '首爾 (ICN)');
  assert.equal(lockup.cityEn, 'Seoul');
  assert.equal(lockup.cityZh, '首爾');
  assert.equal(lockup.airportZh, '仁川');
});
