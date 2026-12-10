// What each severity factor means (why it is captured, how its 0-1 value is read). Mirrors severity/factors.py of the TME repo; the weight and the
// points each factor adds come from the event itself (events.sev_factors), so this file only explains, it never calculates.
// S = 100 x certainty x sum(weight x scaled factor) + spillover; level 1-5 from fixed cut-points; hard floors for catastrophic facts.
export const SEVERITY_FACTORS = {
  // shared by several domains
  intensity: { why: 'The kind of event is a baseline for how serious it is.', scale: 'Topic/subtopic intensity 1-5 from the Gemma-labelled taxonomy, scaled to 0-1.' },
  casualties: { why: 'Human toll is the clearest harm signal.', scale: 'Log of killed + 0.4 x injured + 0.5 x missing + 0.3 x kidnapped, topping out near 1,000.' },
  type_ladder: { why: 'Violence has a ladder of seriousness.', scale: 'Highest rung found: battle/airstrike 0.85, bombing 0.80, massacre/abduction 0.70, shooting 0.55, riot 0.40, protest 0.15.' },
  weapon_class: { why: 'A heavier weapon means more destruction.', scale: 'Nuclear 5, chemical 4.6, missile 3.6, airstrike 3.2, warship 3.0, drone 2.6, artillery 2.4, IED 2.0, small arms 1.0; divided by 5.' },
  state_vs_state: { why: 'Interstate conflict escalates more than internal violence.', scale: '1.0 if initiator and target are different countries and a state actor is involved; 0.6 if two or more countries and conflict words appear.' },
  civilian_targeting: { why: 'Harm to civilians is aggravating.', scale: '1.0 if civilians appear with a violence word in one sentence; 0.5 if civilians are mentioned and the type ladder is at least 0.55.' },
  crowd_size: { why: 'Large gatherings raise the stakes.', scale: 'Log of the crowd number, topping out near 200,000.' },
  actor_salience: { why: 'A head of state or minister changes the stakes.', scale: 'Head of state 1.0, minister 0.65, official 0.4, other 0.2, plus 0.2 if a major power, NATO or the UN is involved.' },
  target_criticality: { why: 'Attacks on critical sites carry second-order risk.', scale: 'Nuclear plant 1.0, grid/pipeline 0.8, telecom/bank 0.75, embassy/hospital/school 0.7, port/airport 0.6, military base 0.55.' },
  location_sensitivity: { why: 'Where an event happens changes its weight.', scale: 'Chokepoint 1.0, disputed zone 0.85, capital 0.6, sea/border 0.5, any located place 0.25, unknown 0.15.' },
  novelty: { why: 'A first-of-its-kind event matters more.', scale: '"First-of-kind" cue (0.8 against 0.3), averaged with how the toll compares with that country\'s history of deadly events (ACLED since 2018).' },
  cross_border: { why: 'International spill raises stakes.', scale: '1.0 if initiator and target are in different countries; 0.6 for cross-border wording; 0.5 if two or more countries are named.' },
  // D02 political
  action_value: { why: 'How drastic the political act is (Goldstein-style).', scale: 'Declares war/invades 1.0, expels/severs ties 0.7, threatens/sanctions 0.6, condemns/accuses 0.25, signs/agrees/visits 0.18.' },
  rupture: { why: 'A break in relations or order is a step change.', scale: '1.0 if a rupture act is in the lead (expelled ambassador, treaty withdrawal, coup, emergency, martial law); 0.6 if only deeper in the text.' },
  n_states: { why: 'More countries involved, wider consequences.', scale: '(number of countries named - 1) / 4, capped at 1.' },
  // D03 economic
  usd_abs: { why: 'Money at stake in absolute terms.', scale: 'Log scale from $10 thousand (0) to $1 trillion (1).' },
  usd_vs_gdp: { why: 'Money relative to the affected economy.', scale: 'Value divided by the country\'s GDP, log-scaled.' },
  sanction_breadth: { why: 'Broad sanctions hit more of an economy.', scale: 'Comprehensive/sectoral/SWIFT/central-bank measures 1.0, ordinary sanctions 0.45, or the number of targets (log).' },
  tariff: { why: 'Tariff rate is the price change imposed on trade.', scale: 'Tariff percent / 100, capped at 1.' },
  commodity_criticality: { why: 'Some goods are strategic.', scale: 'Oil/gas and chips/rare earths/uranium 0.9, food and fertiliser 0.75, steel/copper/coal/EVs and medicines 0.6.' },
  disruption_duration: { why: 'Longer disruptions cost more.', scale: 'Hours of outage (log, up to 90 days), or wording: indefinite 1.0, months 0.7, weeks 0.5, days 0.3.' },
  // D04 maritime
  incident_type: { why: 'What happened at sea.', scale: 'Sinking/missile or drone attack on a ship 1.0, hijack/seizure/blockade 0.8, piracy/boarding 0.6, collision/grounding 0.4, exercise/patrol 0.25.' },
  vessel_type: { why: 'Which vessel is involved.', scale: 'Warships/carriers 0.9, tankers/cargo/merchant 0.8, passenger ferry 0.7, fishing boats 0.3.' },
  chokepoint: { why: 'Chokepoints (Hormuz, Malacca, Suez ...) carry world trade.', scale: '1.0 if a chokepoint is in the lead; 0.6 if only deeper in the text; 0.3 for another sea area.' },
  navy_vs_coast_guard: { why: 'Navies escalate more than coast guards.', scale: 'Navy/warships 1.0 (in the lead), coast guard 0.6, civil 0.1.' },
  shipping_disruption: { why: 'Effect on shipping traffic.', scale: 'Closure/blockade/suspended transit 1.0; war-risk insurance, rerouting or freight effects 0.6.' },
  // D05 military
  strategic_weight: { why: 'How strategic the military act is.', scale: 'Nuclear/hypersonic/ICBM 1.0, missile test or mobilisation 0.65, exercise/deployment 0.45, procurement 0.3.' },
  force_size: { why: 'Scale of forces involved.', scale: 'Log of the larger of troops and 50 x platforms, topping out near 100,000.' },
  contract_value: { why: 'Size of the defence deal.', scale: 'Same dollar scale as usd_abs.' },
  contested_proximity: { why: 'Military activity near a dispute is riskier.', scale: 'Disputed zone 1.0, border or chokepoint 0.6, otherwise 0.2.' },
  // D06 borders
  clash_ladder: { why: 'How violent the border incident is.', scale: 'Deaths at the border 1.0, clash/shelling/standoff 0.75, firing/intrusion 0.55, talks/dispute 0.2.' },
  area: { why: 'Size of the territory at stake.', scale: 'Log of square kilometres, topping out near 100,000.' },
  militarisation: { why: 'Force build-up signals escalation.', scale: '1.0 for two or more build-up cues (deploy, reinforce, fortify ...), 0.6 for one.' },
  treaty_suspension: { why: 'Suspending a treaty removes a safeguard.', scale: '1.0 if a suspension/withdrawal of a treaty or ceasefire is in the lead; 0.6 if deeper in the text.' },
  // D07 cyber
  functional_impact: { why: 'What the cyber incident did.', scale: 'Destructive/critical-infrastructure/ransomware attack 1.0, breach/leak/DDoS 0.65, phishing/malware/espionage 0.4.' },
  critical_sector: { why: 'Hits on hospitals, energy, banks, government matter more.', scale: 'Number of distinct critical sectors named / 3, capped at 1.' },
  scale_records: { why: 'Number of records exposed.', scale: 'Log, topping out at 100 million.' },
  duration: { why: 'Length of an outage.', scale: 'Log of outage hours, topping out near 30 days.' },
  state_attribution: { why: 'A state behind the attack raises the stakes.', scale: '1.0 if state-sponsored/APT attribution is in the lead; 0.6 if deeper.' },
  ransomware: { why: 'Ransomware means extortion and downtime.', scale: '1.0 if ransomware is mentioned, else 0.' },
  // D08 humanitarian
  pop_affected: { why: 'Number of people displaced or affected.', scale: 'Log of displaced + 0.5 x affected, topping out at 5 million.' },
  deaths: { why: 'Death toll in a humanitarian event.', scale: 'Log of killed, topping out at 10,000.' },
  access_constraints: { why: 'Blocked aid makes a crisis worse.', scale: '1.0 if aid access is blocked/besieged/denied in the lead; 0.6 if deeper.' },
  hazard_type: { why: 'The hazard behind the crisis.', scale: 'Famine/genocide 1.0, earthquake/cyclone/epidemic/mass displacement 0.8, flood/drought/outbreak 0.6, aid and relief 0.35.' },
  ipc_phase: { why: 'Food-insecurity phase (IPC).', scale: 'Famine or phase 5 = 1.0, phase 4 = 0.8, phase 3 = 0.5, phase 2 = 0.25.' },
  // D09 terrorism
  gti_index: { why: 'Terrorism harm in Global Terrorism Index style.', scale: 'Log of 3 x killed + 0.5 x injured + 2 x kidnapped, topping out near 3,000.' },
  attack_type: { why: 'The kind of attack.', scale: 'Suicide bombing/mass shooting/massacre 1.0, bomb/ambush/kidnap/assassination 0.7, other attack 0.55, arrest/raid/threat 0.2.' },
  target_type: { why: 'Who or what was hit.', scale: 'Places of worship, schools, markets, hospitals 0.9; civilians with a violent ladder 0.8; government targets 0.7.' },
  major_group: { why: 'Known major armed groups carry more capability.', scale: '1.0 for a major named group (ISIS, Taliban, Hamas, BLA ...); 0.5 for any militant group; 0 otherwise.' },
  baseline_novelty: { why: 'An unusually deadly attack for that country stands out.', scale: 'Where the toll sits among that country\'s deadly events (ACLED); 0.3 when no toll is stated.' },
}

export const SEVERITY_METHOD = [
  'S = 100 × certainty × Σ(weight × scaled factor) + spillover. The "adds" column is 100 × weight × scaled, so the rows add up to S.',
  'Certainty: factual 1.0, claimed 0.85, planned 0.7, denied 0.6. Spillover: +6 points per extra domain, up to +6.',
  'Level 1-5 from fixed cut-points on S (20.1, 30.5, 41.2, 52.3); hard floors raise the level for catastrophic facts (for example 100+ killed = level 5).',
  'Weights are fitted per domain on Gemma pairwise "which is more severe" judgments. The scale is relative and unvalidated: signals, not accuracy.',
]

export function factorInfo(name) {
  return SEVERITY_FACTORS[name] || { why: 'No description recorded for this factor.', scale: '' }
}
