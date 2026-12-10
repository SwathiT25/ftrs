/**
 * ruleDocs.js — Detailed Operational Explanations & Tactical Examples for Airspace Rules
 */

export const RULE_DOCS = {
  'GEO-001': {
    summary: 'Custom Circular Geofence Landing, Takeoff & Proximity Alert.',
    logic: 'Triggers when any aircraft (including those with missing callsigns/registration) enters, operates, lands, or takes off inside user-defined circular geofenced zones (defined by Lat, Lon, and Radius km). Operational thresholds: Helicopters altitude <= 1000 ft and speed <= 80 kts; Other aircraft altitude <= 2000 ft and speed <= 160 kts. Indian aircraft are strictly excluded.',
    severity_rationale: 'CRITICAL severity is assigned to all geofence incursions and landing/takeoff events inside custom security zones.',
    example: {
      callsign: 'UNIDENTIFIED-7612EF',
      hex: '7612EF',
      type: 'Unknown Aircraft / Helicopter',
      country: 'Unregistered 🌐',
      location: 'Northern Border Tactical Perimeter Alpha - Alt: 620 ft, Speed: 55 kts, Dist: 8.4 km from center',
      scenario: 'An unidentified flight without callsign entered a custom 25 km circular geofence zone and descended to 620 ft. The engine generated a CRITICAL alert, triggered multi-channel dispatch, and marked the target in RED on the map.'
    }
  },
  'AIR-001': {
    summary: 'Priority Airbase Landing, Takeoff & Proximity Alert.',
    logic: 'Triggers when any aircraft (military, UAV, commercial, general aviation, or unknown) lands, takes off, or operates within proximity (<= 50 km) of configured priority airbases. Landing/takeoff threshold: Helicopters altitude <= 1000 ft and speed <= 80 kts; Other aircraft altitude <= 2000 ft and speed <= 160 kts.',
    severity_rationale: 'CRITICAL severity is unconditionally assigned whenever an aircraft enters, operates near, or executes landing/takeoff maneuvers at monitored priority airbases.',
    example: {
      callsign: 'UAV-M04',
      hex: '7612CD',
      type: 'Unmanned Aerial Vehicle (UAV) / Other',
      country: 'Foreign 🌐',
      location: 'Minhas Air Base (OPMS) sector - Alt: 850 ft, Speed: 72 kts, Dist: 4.2 km',
      scenario: 'An unidentified flight operating near Minhas Air Base descended below 1,000 ft at 72 kts. The rule engine detected a priority airbase landing/takeoff event, triggered a CRITICAL alert, sent SMTP email notifications, and highlighted the aircraft in RED on the tactical map alongside the target airbase icon.'
    }
  },
  'MIL-001': {
    summary: 'Military aircraft of any other country enters or lands in the airspace of a monitored country.',
    logic: 'Monitored countries: Pakistan, China, Nepal, Bhutan, Bangladesh, Myanmar, Sri Lanka, Iran, Turkey, Afghanistan. Airspace is decided from the aircraft position against country borders plus 12 nautical miles of territorial sea. Fires when a military aircraft whose registration country differs from that airspace enters or lands in it. One alert per aircraft, country and sortie; a later landing updates the same alert. Indian aircraft are never evaluated.',
    severity_rationale: 'Always CRITICAL. The alert is raised only when BOTH facts are confirmed: the aircraft is military (category from the data source, or a stage-1 master-registry match / operator verification) AND its registration country is known (from the data source, a stage-1 registry match, or operator-verified). Predicted countries (ICAO hex block guesses) and "Unknown" never raise this alert until an operator verifies the country.',
    example: {
      callsign: 'RCH871',
      hex: 'AE1234',
      type: 'Military Transport',
      country: 'United States 🇺🇸',
      location: 'Entered Pakistan airspace near Lahore at 28,000 ft (442 kts)',
      scenario: 'A US military transport, confirmed Military by the data source and with a registry-confirmed US registration, crossed into Pakistani airspace. The engine raised a CRITICAL MIL-001 alert; when the aircraft later landed in Pakistan the same alert was updated to "landed".'
    }
  },
  'MIL-002': {
    summary: 'Military aircraft of a monitored country enters or lands in a non-monitored country (India included).',
    logic: 'Fires when a military aircraft registered in a monitored country is in the airspace (borders + 12 nm) of any country that is not itself monitored, India included. A flight between two monitored countries (for example Pakistan to China) is reported by MIL-001 instead. One alert per aircraft, country and sortie; a later landing updates the same alert.',
    severity_rationale: 'Always CRITICAL, with the same confirmation requirement as MIL-001: military category and registration country must come from the data source, a stage-1 registry match or an operator, never a prediction.',
    example: {
      callsign: 'PAF3012',
      hex: '760A12',
      type: 'Military Transport',
      country: 'Pakistan 🇵🇰',
      location: 'Entered United Arab Emirates airspace, landed near Dubai',
      scenario: 'A Pakistan Air Force transport (registry-confirmed Pakistan, data-source Military) left Pakistani airspace and landed in the UAE. MIL-002 raised a CRITICAL alert on entry and was updated to "landed".'
    }
  },
  'MIL-003': {
    summary: 'Military aircraft of a monitored country moves from one location to another inside its own country.',
    logic: 'Fires once per sortie when a military aircraft registered in a monitored country, still inside its own airspace and never having left it during the sortie, has moved at least 50 km (configurable) from where the sortie began. Parked or short local movements do not fire it.',
    severity_rationale: 'HIGH. Same confirmation requirement as MIL-001/002 (confirmed military category and registration country).',
    example: {
      callsign: 'PAF786',
      hex: '7612AB',
      type: 'F-16 Block 52',
      country: 'Pakistan 🇵🇰',
      location: 'Sargodha to Rawalpindi sector, 130 km from sortie start',
      scenario: 'A Pakistan Air Force aircraft with a confirmed Pakistan registration relocated 130 km inside Pakistani airspace. MIL-003 raised one HIGH alert for the sortie.'
    }
  },
  'RULE-001': {
    summary: 'Aircraft broadcasting emergency transponder squawk codes (7700, 7500, 7600, 7400).',
    logic: 'Evaluates the 4-digit octal transponder squawk code in real-time ADS-B telemetry stream against emergency presets: 7700 (General Emergency), 7500 (Hijack / Unlawful Interference), 7600 (Radio Communication Failure), 7400 (Unmanned Air Vehicle Loss of Link).',
    severity_rationale: 'Always CRITICAL for 7700 and 7500 squawks. Transponders broadcasting 7600 radio loss default to HIGH severity.',
    example: {
      callsign: 'THS00033',
      hex: '40E9445B',
      type: 'Commercial / Tactical Cargo',
      country: 'Turkey 🇹🇷',
      location: 'Arabian Sea corridor, descending rapidly from 28,000 ft',
      scenario: 'Flight THS00033 changed squawk code from 1200 to 7700 while in flight. The anomaly engine immediately triggered a CRITICAL Emergency Alert, popped an audio siren, and highlighted the aircraft in pulsing red on all monitor screens.'
    }
  },
  'RULE-005': {
    summary: 'Aircraft breaches restricted or prohibited airspace sector polygon boundaries.',
    logic: 'Performs point-in-polygon spatial testing of ADS-B position coordinates against defined Restricted Areas, No-Fly Zones, and Sensitive Air Corridors.',
    severity_rationale: 'CRITICAL when aircraft type AND registration country are verified (e.g. verified foreign military). MEDIUM when aircraft type or country is unknown. Indian flights are never alerted.',
    example: {
      callsign: 'KITE60',
      hex: '40ED5CD4',
      type: 'Reconnaissance UAV',
      country: 'Foreign',
      location: '28.50° N, 76.90° E (Breached Air Defence Identification Zone)',
      scenario: 'An aircraft entered the 50km buffer of a restricted defense corridor. Point-in-polygon logic detected the incursion, verified known metadata, and flagged a CRITICAL Boundary Violation alert.'
    }
  },
  'RULE-006': {
    summary: 'Telemetry callsign or painted livery does not match registered aircraft ICAOHEX or operator.',
    logic: 'Compares real-time callsign prefix against master registry database. Triggers when a flight uses a commercial callsign while registered as military/private or vice versa.',
    severity_rationale: 'HIGH severity. Deceptive callsign usage is a common tactic for unauthorized surveillance or spoofing.',
    example: {
      callsign: 'PIA101',
      hex: 'AE67A3',
      type: 'P-8A Poseidon Maritime Surveillance',
      country: 'Foreign',
      location: 'Arabian Sea Maritime Watch Zone',
      scenario: 'An ADS-B emitter broadcast callsign "PIA101" (commercial airliner), but the hardware hex code "AE67A3" belongs to a military maritime surveillance plane. The system flagged a Livery/Operator Mismatch anomaly.'
    }
  },
  'RULE-007': {
    summary: 'Discrepancy between barometric altitude (alt_baro) and GPS geometric altitude (alt_geom).',
    logic: 'Calculates absolute difference |alt_baro - alt_geom|. Triggers when the mismatch exceeds the configured threshold (e.g. > 4,000 ft), indicating altitude spoofing or sensor malfunction.',
    severity_rationale: 'MEDIUM to HIGH severity depending on magnitude of discrepancy.',
    example: {
      callsign: 'UNKNOWN',
      hex: '800E8B',
      type: 'Unknown Aircraft',
      country: 'Unknown',
      location: 'Upper Airspace Sector',
      scenario: 'Barometric altimeter reported 12,000 ft while GPS geometric sensors reported 18,500 ft (6,500 ft mismatch). Triggered Altimeter Spoofing anomaly for electronic warfare investigation.'
    }
  },
  'RULE-009': {
    summary: 'Aircraft flying low-altitude circular or loitering patterns over a concentrated area.',
    logic: 'Analyzes trajectory heading changes, bounding box radius, and loitering duration. Triggers when circling duration exceeds threshold (e.g. > 55 mins) below ceiling altitude (e.g. 8,000 ft).',
    severity_rationale: 'HIGH severity due to potential aerial reconnaissance, photography, or surveillance over sensitive ground infrastructure.',
    example: {
      callsign: 'ORBIT99',
      hex: 'A07E04',
      type: 'Light Surveillance',
      country: 'Unknown',
      location: '31.40° N, 74.30° E (Loitering for 65 mins at 4,500 ft)',
      scenario: 'Aircraft executed 8 continuous 360-degree holding loops at 4,500 ft altitude over a 65-minute window. Flagged for Low-Altitude Circling Reconnaissance.'
    }
  },
  'RULE-010': {
    summary: 'Aircraft route deviates spatially from established historical Pattern-of-Life (PoL) corridors.',
    logic: 'Compares current flight coordinates against historic density heatmaps and corridor polylines. Triggers when off-corridor offset exceeds threshold (e.g. > 0.15 degrees / ~15 km).',
    severity_rationale: 'MEDIUM severity when commercial flights stray off-airway; HIGH if near military zones.',
    example: {
      callsign: 'UAE412',
      hex: '896011',
      type: 'B773 Commercial Cargo',
      country: 'UAE 🇦🇪',
      location: 'Diverted 45 km south of standard Dubai-Kathmandu flight corridor',
      scenario: 'A commercial cargo flight deviated 45 km off its standard flight airway into unmonitored sectors. Flagged for Spatial PoL Anomaly.'
    }
  },
  'RULE-011': {
    summary: 'Aircraft operating outside standard temporal schedules for its registered flight route.',
    logic: 'Checks departure and arrival timestamps against historical schedule distributions. Triggers when flight operates outside the normal time window (e.g. > 3 hours deviation).',
    severity_rationale: 'MEDIUM severity.',
    example: {
      callsign: 'CGO882',
      hex: '78012F',
      type: 'Freighter',
      country: 'Foreign',
      location: 'Departed at 03:15 AM UTC (Historical route window: 02:00 PM - 06:00 PM)',
      scenario: 'A unscheduled freight run departed 11 hours off standard schedule, triggering a Temporal Pattern-of-Life anomaly for verification.'
    }
  },
  'RULE-012': {
    summary: 'Aircraft exhibiting abnormal speed, acceleration, or vertical rate profile for its type.',
    logic: 'Computes statistical z-scores for ground speed and vertical rate against baseline distribution for the specific aircraft category.',
    severity_rationale: 'MEDIUM severity.',
    example: {
      callsign: 'HELICOPTER1',
      hex: '7100AA',
      type: 'Rotorcraft',
      country: 'Civilian',
      location: 'Cruising at 380 kts at 12,000 ft',
      scenario: 'A helicopter hex code reported ground speeds of 380 kts (exceeding physical rotorcraft limits), indicating signal corruption or spoofing.'
    }
  },
  'RULE-013': {
    summary: 'Sudden drop in GNSS satellite navigation accuracy or figure of merit.',
    logic: 'Monitors ADS-B NACp (Navigation Accuracy Category for Position) and SIL (Source Integrity Level) metrics. Triggers on sudden drops.',
    severity_rationale: 'HIGH severity in operational zones due to potential GPS jamming or spoofing.',
    example: {
      callsign: 'TACAIR1',
      hex: '401234',
      type: 'Fighter Jet',
      country: 'Foreign',
      location: 'Border Sector 4',
      scenario: 'NACp figure dropped from 10 (30m accuracy) to 0 (>10km uncertainty) within 15 seconds over active border airspace.'
    }
  },
  'RULE-014': {
    summary: 'Sudden total loss of ADS-B signal transmission while airborne at high altitude.',
    logic: 'Triggers when a tracked flight at high altitude (> 10,000 ft) suddenly stops transmitting ADS-B packets without prior descent to ground level.',
    severity_rationale: 'HIGH severity. Could indicate transponder deactivation, technical emergency, or radar masking.',
    example: {
      callsign: 'SHADOW1',
      hex: '40EB66B0',
      type: 'Military Jet',
      country: 'Foreign',
      location: 'Signal lost at 32,000 ft over open sea',
      scenario: 'Flight was broadcasting at 32,000 ft and 450 kts, then completely disappeared from ADS-B feed for over 15 minutes without landing.'
    }
  },
  'RULE-015': {
    summary: 'Primary radar target detected without corresponding ADS-B transponder emission.',
    logic: 'Compares primary radar tracks against secondary ADS-B/Mode-S feeds. Triggers when radar sees a metallic target without ADS-B data.',
    severity_rationale: 'CRITICAL severity for defense readiness.',
    example: {
      callsign: 'UNID-TARGET',
      hex: 'UNKNOWN',
      type: 'Uncorrelated Target',
      country: 'Unknown',
      location: 'Northern Air Defense Sector',
      scenario: 'Ground radar painted an inbound target at Mach 0.9, but no ADS-B transponder signal was broadcast. Flagged for Immediate Scramble Review.'
    }
  },
  'RULE-016': {
    summary: 'Military aircraft turns off IFF/ADS-B transponder upon approaching border zone.',
    logic: 'Triggers when a military aircraft flying towards a monitored border buffer (< 50 km) cuts transponder transmission.',
    severity_rationale: 'CRITICAL severity.',
    example: {
      callsign: 'STRIKE1',
      hex: 'AE5C40',
      type: 'F-35A Lightning II',
      country: 'Foreign Military',
      location: '30 km from monitored border',
      scenario: 'Military strike fighter turned off ADS-B transponder 30 km prior to border entry point.'
    }
  },
  'RULE-017': {
    summary: 'Same aircraft hex code breaches restricted airspace multiple times within a short timeframe.',
    logic: 'Tracks historical anomaly occurrences per hex code. Triggers when total incursions >= configured threshold (e.g. >= 2 incursions in 24h).',
    severity_rationale: 'CRITICAL severity due to repeated deliberate probing.',
    example: {
      callsign: 'PROBE01',
      hex: '738A69',
      type: 'SIGINT Reconnaissance',
      country: 'Foreign Military',
      location: 'Border Zone Sector 2',
      scenario: 'Aircraft breached the 50km border buffer twice in a single 6-hour window, indicating active Electronic Intelligence (ELINT) probing.'
    }
  },
  'RULE-018': {
    summary: 'Multiple foreign military aircraft entering the same airspace sector simultaneously.',
    logic: 'Evaluates spatial cluster density of active military flights within a 100 km radius.',
    severity_rationale: 'CRITICAL severity.',
    example: {
      callsign: 'FLIGHT-ALPHA',
      hex: 'MULTI-HEX',
      type: 'Formation Air Group',
      country: 'Foreign Military',
      location: 'Western Air Sector',
      scenario: '4 foreign military transport and tanker aircraft entered the sector simultaneously, indicating a strategic deployment exercise.'
    }
  },
  'RULE-019': {
    summary: 'Aircraft executing racetrack or lawnmower surveillance patterns along border perimeter.',
    logic: 'Analyzes flight track geometry for parallel leg sweeps and 180-degree turns aligned with border coordinates.',
    severity_rationale: 'HIGH severity.',
    example: {
      callsign: 'SCANNER2',
      hex: '40FE12',
      type: 'AEW&C Airborne Early Warning',
      country: 'Foreign Military',
      location: 'Parallel to Border Corridor',
      scenario: 'AEW&C aircraft executed 5 parallel scanning legs 20 km off border line over 2 hours.'
    }
  },
  'RULE-020': {
    summary: 'Unannounced flight movement through strategic proxy transit corridors.',
    logic: 'Detects flights passing through designated international proxy transit corridors without diplomatic clearance logs.',
    severity_rationale: 'HIGH severity.',
    example: {
      callsign: 'PROXY9',
      hex: '7C1234',
      type: 'Transport',
      country: 'Foreign',
      location: 'Proxy Corridor Alpha',
      scenario: 'Aircraft navigated diplomatic transit corridor without active clearance identifier.'
    }
  },
  'RULE-021': {
    summary: 'Aircraft executing rapid or extreme vertical rate descent/climb exceeding normal limits.',
    logic: 'Evaluates vertical rate (vertical_rate). Triggers when |vertical_rate| > 3,000 ft/min (Rapid) or > 5,000 ft/min (Extreme).',
    severity_rationale: 'HIGH severity for extreme altitude drops.',
    example: {
      callsign: 'DIVING1',
      hex: '7CF9C5',
      type: 'Military Jet',
      country: 'Singapore 🇸🇬',
      location: 'Descent from 28,000 ft to 1,925 ft',
      scenario: 'Aircraft executed a rapid dive at -6,500 ft/min vertical rate. System flagged Extreme Altitude Delta anomaly.'
    }
  }
};

/**
 * Helper to fetch doc for a rule code with fallback for custom rules
 */
export function getRuleDoc(ruleCode, ruleName, ruleCategory, ruleDesc) {
  if (RULE_DOCS[ruleCode]) {
    return RULE_DOCS[ruleCode];
  }

  // Fallback for custom user rules or unknown rule codes
  return {
    summary: ruleDesc || 'User-defined custom anomaly detection rule.',
    logic: `Evaluated in real-time by the rule engine against incoming telemetry metrics using configured threshold parameters.`,
    severity_rationale: 'Dynamic severity level assigned based on administrative configuration and risk parameters.',
    example: {
      callsign: 'CUSTOM-TARGET',
      hex: ruleCode || 'CUSTOM-01',
      type: ruleCategory || 'Custom Category',
      country: 'Monitored Airspace',
      location: 'Active Telemetry Stream',
      scenario: `Custom rule "${ruleName || ruleCode}" triggered when telemetry matched user-configured threshold conditions.`
    }
  };
}
