// Aircraft the map always shows red: the IL-76 series and the VIP fleet (a standing customer rule, not a rule-engine alert).
// highInterestReason() says so in words wherever such an aircraft is red.
export const VIP_REGS = [
  'B-4092', 'B-4008', 'B-4009', 'B-4018', 'B-4019', 'B-4020', 'B-4021', 
  'B-4052', 'B-4053', 'B-4023', 'B-4026', 'B-4005', 'B-4006', 'B-4007', 
  'B-4010', 'B-4011', 'B-4060', 'B-4061', 'B-4062', 'B-4063', 'B-4064',
  'J-756', 'J-758', 'J-755', 'BFH267', 'PAF754'
];
export const VIP_HEXES = [
  '7a385c', '7b0b31', '79c7d0', '7bb038', '7bb037', '7bb0e1', '7a385d', 
  '78042a', '7a385e', '780445', '780448', '7a385f', '7a3860', '780485', 
  '78048d', '7803ce', '780074', '780075', '7800c9', '7800ca', '762bf4', '766021'
];

export function highInterestReason(flight) {
  const raw = (flight && flight.raw) || {};
  const model = String((flight && flight.aircraft) || raw.aircraft_model || raw.model || raw.aircraft_type || (flight && flight.type) || '').toLowerCase();
  if (model.includes('il76') || model.includes('il-76') || model.includes('ilyushin 76') || model.includes('ilyushin-76')) {
    return 'High-interest aircraft: IL-76 series (always shown red; no alert has been raised)';
  }
  const hex = String((flight && flight.hex) || raw.hex || '').toLowerCase().trim();
  const reg = String((flight && flight.registration) || raw.registration || '').toUpperCase().trim();
  if ((flight && flight.is_vip) || raw.is_vip || VIP_HEXES.includes(hex) || VIP_REGS.some(v => reg.includes(v))) {
    return 'High-interest aircraft: VIP fleet (always shown red; no alert has been raised)';
  }
  return null;
}
