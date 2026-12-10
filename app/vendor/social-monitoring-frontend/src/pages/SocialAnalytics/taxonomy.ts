export interface SecurityTheme {
    id: string;
    label: string;
}

export interface SecuritySubtopic {
    id: string;
    themeId: string;
    label: string;
}

export const SECURITY_THEMES: SecurityTheme[] = [
    { id: "", label: "Any security theme" },
    { id: "D01 - Conflict, Coercion & Security", label: "D01 · Conflict, Coercion & Security" },
    { id: "D02 - Political, Diplomatic & Governance", label: "D02 · Political, Diplomatic & Governance" },
    { id: "D03 - Economic, Trade & Infrastructure", label: "D03 · Economic, Trade & Infrastructure" },
    { id: "D04 - Maritime Security & Operations", label: "D04 · Maritime Security & Operations" },
    { id: "D05 - Military & Defence", label: "D05 · Military & Defence" },
    { id: "D06 - Borders, Territory & Transboundary Resources", label: "D06 · Borders, Territory & Transboundary Resources" },
    { id: "D07 - Technology, Cyber & Hybrid Security", label: "D07 · Technology, Cyber & Hybrid Security" },
    { id: "D08 - Humanitarian & Civilian Security", label: "D08 · Humanitarian & Civilian Security" },
    { id: "D09 - Terrorism, Insurgency & Internal Security", label: "D09 · Terrorism, Insurgency & Internal Security" },
];

export const SUBTOPICS_CATALOG: SecuritySubtopic[] = [
    { id: "D01.T01", themeId: "D01", label: "D01.T01 · Threats & Coercive Signalling" },
    { id: "D01.T02", themeId: "D01", label: "D01.T02 · Political Protest & Civil Unrest" },
    { id: "D01.T03", themeId: "D01", label: "D01.T03 · Military & Police Posturing (Crisis Escalation)" },
    { id: "D01.T04", themeId: "D01", label: "D01.T04 · Diplomatic & Economic Coercion" },
    { id: "D01.T05", themeId: "D01", label: "D01.T05 · Domestic Coercion & Enforcement" },
    { id: "D01.T06", themeId: "D01", label: "D01.T06 · Political & Unconventional Violence (Non-Terrorist)" },
    { id: "D01.T07", themeId: "D01", label: "D01.T07 · Conventional Military Conflict" },

    { id: "D02.T01", themeId: "D02", label: "D02.T01 · Bilateral Political & Diplomatic Relations" },
    { id: "D02.T02", themeId: "D02", label: "D02.T02 · Multilateral & International Relations" },
    { id: "D02.T03", themeId: "D02", label: "D02.T03 · Domestic Political Stability" },
    { id: "D02.T04", themeId: "D02", label: "D02.T04 · Elections, Policy & Legislative Change" },

    { id: "D03.T01", themeId: "D03", label: "D03.T01 · Economic, Trade & Sanctions Relations" },
    { id: "D03.T02", themeId: "D03", label: "D03.T02 · Belt & Road Initiative (incl. CPEC)" },
    { id: "D03.T03", themeId: "D03", label: "D03.T03 · Energy Security" },
    { id: "D03.T04", themeId: "D03", label: "D03.T04 · Infrastructure, Supply Chains & Strategic Locations" },

    { id: "D04.T01", themeId: "D04", label: "D04.T01 · Maritime Security Policy & Diplomacy" },
    { id: "D04.T02", themeId: "D04", label: "D04.T02 · Naval Operations & Exercises" },
    { id: "D04.T03", themeId: "D04", label: "D04.T03 · Maritime Domain Awareness & Institutions" },
    { id: "D04.T04", themeId: "D04", label: "D04.T04 · Undersea, Unmanned & Survey Systems" },
    { id: "D04.T05", themeId: "D04", label: "D04.T05 · Maritime Incidents & Shipping Security" },

    { id: "D05.T01", themeId: "D05", label: "D05.T01 · Defence Relations & Cooperation" },
    { id: "D05.T02", themeId: "D05", label: "D05.T02 · Defence Capabilities & Acquisition" },
    { id: "D05.T03", themeId: "D05", label: "D05.T03 · Military Operations, Deployment & Logistics" },
    { id: "D05.T04", themeId: "D05", label: "D05.T04 · Nuclear, Strategic & Arms Control" },

    { id: "D06.T01", themeId: "D06", label: "D06.T01 · Border & Territorial Affairs" },
    { id: "D06.T02", themeId: "D06", label: "D06.T02 · Shared Rivers, Dams & Transboundary Water" },

    { id: "D07.T01", themeId: "D07", label: "D07.T01 · Technology & Digital Policy" },
    { id: "D07.T02", themeId: "D07", label: "D07.T02 · Cyber Operations & Illicit Cyber Activity" },
    { id: "D07.T03", themeId: "D07", label: "D07.T03 · Espionage & Information Operations" },
    { id: "D07.T04", themeId: "D07", label: "D07.T04 · Space & Electronic Warfare" },

    { id: "D08.T01", themeId: "D08", label: "D08.T01 · Humanitarian Crisis & Relief" },
    { id: "D08.T02", themeId: "D08", label: "D08.T02 · Civilian Protection & Access Disputes" },

    { id: "D09.T01", themeId: "D09", label: "D09.T01 · Terrorism & Militant Attacks" },
    { id: "D09.T02", themeId: "D09", label: "D09.T02 · Radicalisation, Financing & Trafficking" },
    { id: "D09.T03", themeId: "D09", label: "D09.T03 · Internal Conflict & Peace Processes" },
    { id: "D09.T04", themeId: "D09", label: "D09.T04 · Political Violence, Rioting & Internal Security" },
    { id: "D09.T05", themeId: "D09", label: "D09.T05 · Separatism, Insurgency & Extremism" },
];
