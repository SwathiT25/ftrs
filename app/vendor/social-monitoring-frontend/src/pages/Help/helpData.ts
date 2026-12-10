import type React from "react";

export interface HelpIndexSubsection {
  id: string;
  num: string;
  title: string;
}

export interface HelpIndexSection {
  id: string;
  num: string;
  title: string;
  subsections: HelpIndexSubsection[];
}

export interface ContentBlockImage {
  type: 'image';
  src: string;
  caption: string;
  alt: string;
}

export interface ContentBlockCallout {
  type: 'callout';
  text: string;
  kind?: 'info' | 'warning' | 'tip';
}

export type ContentBlock = string | ContentBlockImage | ContentBlockCallout;

export interface HelpSubsection {
  id: string;
  num: string;
  title: string;
  purpose?: string;
  whyItIsThere?: string;
  howToUse?: string[];
  content?: ContentBlock[];
  table?: {
    headers: string[];
    rows: (string | React.ReactNode)[][];
  };
  keyTakeaways?: string[];
}

export interface HelpSection {
  id: string;
  num: string;
  title: string;
  badge: string;
  subsections: HelpSubsection[];
}

export const HELP_INDEX: HelpIndexSection[] = [
  {
    id: "intro",
    num: "1",
    title: "Introduction & Module Overview",
    subsections: [
      { id: "purpose-user-guide", num: "1.1", title: "Purpose of this User Guide" },
      { id: "platform-capabilities", num: "1.2", title: "Platform Capabilities & Value" },
      { id: "navigating-sidebar", num: "1.3", title: "Navigating the Platform Sidebar" },
    ]
  },
  {
    id: "social-signal-monitor",
    num: "2",
    title: "Social Signal Monitor & Analytics (5 Pillars)",
    subsections: [
      { id: "analytics-why", num: "2.1", title: "Overview: Social Signal 5 Pillars" },
      { id: "pillar-trending", num: "2.2", title: "Pillar 1: Trending Topics & News Themes" },
      { id: "pillar-viral", num: "2.3", title: "Pillar 2: Viral Posts & Breakout Stories" },
      { id: "pillar-cross-platform", num: "2.4", title: "Pillar 3: Cross-Platform Spread & Story Movement" },
      { id: "pillar-sentiment", num: "2.5", title: "Pillar 4: Sentiment & Audience Reactions" },
      { id: "pillar-entities", num: "2.6", title: "Pillar 5: Entity Tracking & Mention Catalog" },
    ]
  },
  {
    id: "post-viewer",
    num: "3",
    title: "Post Viewer & Intelligence Feed",
    subsections: [
      { id: "post-viewer-why", num: "3.1", title: "What is Post Viewer" },
      { id: "multi-dim-filters", num: "3.2", title: "How to Use the Filters" },
      { id: "intel-card-telemetry", num: "3.3", title: "What the Post Cards Show" },
      { id: "translation-editing", num: "3.4", title: "Editing Translations" },
    ]
  },
  {
    id: "data-dashboard",
    num: "4",
    title: "Data Dashboard & System Status",
    subsections: [
      { id: "dashboard-why", num: "4.1", title: "What is Data Dashboard" },
      { id: "operational-overview", num: "4.2", title: "System Metrics & Platform Health" },
      { id: "pipeline-execution-log", num: "4.3", title: "3-Stage Processing Pipeline" },
      { id: "system-status-grid", num: "4.4", title: "Platform Scraper Status Grid" },
      { id: "translation-stats", num: "4.5", title: "Translation Statistics" },
    ]
  },
  {
    id: "platforms-catalogue",
    num: "5",
    title: "Monitored Platforms Catalogue",
    subsections: [
      { id: "ecosystem-overview", num: "5.1", title: "Supported Social Platforms (21+ Networks)" },
      { id: "sub-modules-arch", num: "5.2", title: "Platform Sub-Menu Pages" },
    ]
  },
  {
    id: "analyst-playbooks",
    num: "6",
    title: "Step-by-Step User Workflows",
    subsections: [
      { id: "playbook-disinfo", num: "6.1", title: "Workflow 1: Tracking a Breaking News Story" },
      { id: "playbook-crossplatform", num: "6.2", title: "Workflow 2: Checking Cross-Platform Spread" },
      { id: "playbook-entity-risk", num: "6.3", title: "Workflow 3: Monitoring Key People & Places" },
      { id: "playbook-diagnostics", num: "6.4", title: "Workflow 4: Verifying System Health" },
    ]
  }
];

export const HELP_SECTIONS: HelpSection[] = [
  {
    id: "intro",
    num: "1",
    title: "Introduction & Module Overview",
    badge: "CORE ARCHITECTURE",
    subsections: [
      {
        id: "purpose-user-guide",
        num: "1.1",
        title: "Purpose of this User Guide",
        purpose: "Provide a clear, simple, and complete instructional manual for users and administrators operating the Social Monitoring module.",
        whyItIsThere: "Understanding large volumes of social media posts requires a simple, straightforward guide. This document explains what every feature does, what information each tab displays, how to use all filter controls, and what every column in the data tables represents without requiring programming knowledge.",
        content: [
          "The Social Monitoring module collects, translates, and organizes news and discussions across 21+ major global social platforms, including YouTube, Facebook, Instagram, Reddit, X (Twitter), TikTok, Telegram, WhatsApp, Baidu, Weibo, and others.",
          "This guide enables all users and administrators to easily navigate the interface, find important news developments, inspect live source posts, and monitor data processing pipelines."
        ],
        keyTakeaways: [
          "Covers all 5 Social Signal pillars: Trending Topics, Viral Posts, Cross-Platform Spread, Sentiment & Audience, and Entity Tracking.",
          "Explains how to search and filter across 2,500,000+ posts with automated English translations.",
          "Describes how user accounts are unified with the main platform user directory."
        ]
      },
      {
        id: "platform-capabilities",
        num: "1.2",
        title: "Platform Capabilities & Value",
        purpose: "Deliver unified real-time visibility across global, regional, and messaging platforms in one place.",
        whyItIsThere: "News and social discussions spread across multiple different apps and languages at the same time. Monitoring them with separate websites is slow and incomplete. This module gathers all data into one centralized screen.",
        content: [
          "Core Capabilities:",
          "• Multi-Platform Collection: Continuous data harvesting from 21+ social networks and messaging apps.",
          "• Automated AI Translation: Machine translation of foreign language posts (such as Chinese, Hindi, Urdu, Bengali, Nepali, Arabic, and Russian) into plain English, while keeping the original text accessible.",
          "• Trending News Detection: Automatic ranking of the fastest growing topics and themes based on post volume and acceleration.",
          "• Cross-Platform Tracking: Tracking identical or similar stories as they jump from one platform to another.",
          "• Entity Recognition: Automatic identification and counting of key people, locations, organizations, and events."
        ],
        table: {
          headers: ["Layer", "What It Does", "Output Shown to User"],
          rows: [
            ["Data Collection", "Runs scheduled scrapers across 21+ platforms", "Raw posts, timestamps, author handles, and engagement numbers"],
            ["Translation", "Translates foreign posts into English", "Dual-view cards showing original native script and English translation"],
            ["Signal Analytics", "Calculates growth rates and acceleration scores", "Top trending news topics, breakout viral posts, and spread timelines"],
            ["Entity Catalog", "Identifies names of people, places, and groups", "Ranked lists of most-mentioned entities and mention volume"]
          ]
        }
      },
      {
        id: "navigating-sidebar",
        num: "1.3",
        title: "Navigating the Platform Sidebar",
        purpose: "Explain the sidebar navigation items and how to switch between different screens.",
        whyItIsThere: "The sidebar on the left lets users quickly jump between the analytics dashboard, the post search feed, the platform health monitor, and user documentation.",
        content: [
          {
            type: "image",
            src: "/social-app/help/navigation-sidebar.png",
            caption: "Figure 1.3: Social Monitoring Sidebar Navigation with Platform Sub-Menus and Help at the End",
            alt: "Social Monitoring Sidebar Navigation Preview"
          },
          "The left sidebar contains the following sections:",
          "• Social Analytics (/social-analytics): The primary analysis center featuring the 5 tabs: Trending Topics, Viral Posts, Cross-Platform Spread, Sentiment & Audience, and Entity Tracking.",
          "• Post Viewer (/post-viewer): The comprehensive search page where you can search, filter, read, and export individual posts from the database.",
          "• Data Dashboard (/dashboard): System operational status, showing scraping progress and health across all platforms.",
          "• Platforms Sub-Menu: Expandable list of all 21+ connected platforms (YouTube, Facebook, Reddit, TikTok, Baidu, Telegram, etc.) with individual platform metrics and logs.",
          "• Help (/help): This operational user guide (deliberately positioned as the last navigation item for instant reference).",
          "Note: User profile settings and admin user management are integrated with the main platform sidebar (User Profile icon and Admin Panel gear icon)."
        ]
      }
    ]
  },
  {
    id: "social-signal-monitor",
    num: "2",
    title: "Social Signal Monitor & Analytics (5 Pillars)",
    badge: "OPERATIONAL INTEL SUITE",
    subsections: [
      {
        id: "analytics-why",
        num: "2.1",
        title: "Overview: Social Signal 5 Pillars",
        purpose: "Explain the layout and purpose of the 5 analytical tabs in the Social Signal Monitor.",
        whyItIsThere: "Millions of social posts are published every day. The Social Signal Monitor organizes these posts into 5 distinct angles so users can immediately see what is trending, what is viral, how stories spread, public sentiment, and key entities involved.",
        content: [
          {
            type: "callout",
            kind: "info",
            text: "All 5 tabs share the same date range selector. When you change the date range (e.g. Last 7d or Last 30d), all 5 tabs immediately update to show data for that time period."
          }
        ]
      },
      {
        id: "pillar-trending",
        num: "2.2",
        title: "Pillar 1: Trending Topics & News Themes",
        purpose: "Show top trending news and discussions grouped by topics and security themes.",
        whyItIsThere: "Users need to know which news topics are gaining sudden attention right now, whether the discussion is growing or slowing down, and which platforms are driving it.",
        content: [
          {
            type: "image",
            src: "/social-app/help/trending-topics.png",
            caption: "Figure 2.2: Trending Topics Dashboard showing Top Emergence Leaders, Growth %, and the Trending Topics Table",
            alt: "Trending Topics Interface Preview"
          },
          "1. What is shown on this screen:",
          "• In Trending Topics, we show the top trending news based on topics. The top 5 leaders are highlighted in summary cards at the top, followed by a complete table listing all trending themes.",
          "• For each topic, the system shows how many posts were published, whether discussion is growing compared to previous days, and the current lifecycle stage ('rising', 'peak', or 'declining').",
          "",
          "2. How to use the filters:",
          "• DATE RANGE: Choose between 'Last 1d', 'Last 7d', 'Last 14d', 'Last 30d', or 'Full window'. You can also type custom From and To dates and click 'Apply dates'.",
          "• All platforms: Click this dropdown to filter for a single platform (e.g., YouTube only, or X only) or leave it on 'All platforms'.",
          "• Search topic or text: Type any word or topic title to filter the list.",
          "• Security theme dropdown: Filter by a broad category, such as D01 (Conflict, Coercion & Security), D02 (Political, Diplomatic & Governance), or D08 (Humanitarian & Civilian Security).",
          "• Subtopic dropdown: Further narrow down to specific subcategories (e.g., Conventional Military Conflict or Bilateral Relations).",
          "• Checkboxes: 'Include Not Relevant' and 'Include Needs Review' allow you to include or exclude low-confidence items.",
          "• Search & Reset: Click 'Search' to apply your filter selections, or 'Reset' to return to defaults.",
          "",
          "3. What the Table and Columns show:"
        ],
        table: {
          headers: ["Column Name", "What It Shows", "How to Interpret It"],
          rows: [
            ["Theme", "The geopolitical or news category of the topic", "Example: 'D01 - Conflict, Coercion & Security' identifies defense and conflict discussions."],
            ["Posts", "Total number of collected posts in the selected date window", "Higher number indicates heavier overall volume."],
            ["Growth", "Percentage change compared to the previous time period", "Green (+41.8%) means volume is growing; Red (-45.9%) means volume is dropping."],
            ["Emergence", "Acceleration score measuring how fast the topic is gaining speed", "Scores above 2.0 mean fast growth; scores above 3.0 mean an extraordinary breakout surge."],
            ["Min q", "Statistical breakout probability test", "Values below 0.05 (q < 0.05) confirm that the spike is a statistically significant burst, not random noise."],
            ["Alert days / Burst days", "Number of days in the window with high volume spikes", "Shows how sustained the attention has been across the calendar."],
            ["Momentum", "Velocity and direction of new discussions", "Positive values indicate the topic is actively accelerating today."],
            ["Platforms", "Number of distinct social platforms with posts on this topic", "Shows how widely distributed the topic is across different networks."],
            ["Stage", "Current lifecycle status of the topic", "'rising' = growing fast; 'peak' = at highest volume plateau; 'declining' = cooling down."],
            ["Actions (Posts)", "Direct action button to view individual posts", "Clicking 'Posts' or 'Inspect Posts' takes you directly to Post Viewer with these exact posts loaded."]
          ]
        },
        howToUse: [
          "1. Select your preferred date range (Last 7d is recommended for weekly situation summaries).",
          "2. Look at the top 'Why these are trending' cards to see the top 5 fastest accelerating subjects.",
          "3. Use the filter panel on the right to narrow by platform or specific security theme.",
          "4. Click 'Inspect Posts' on any row to read the actual social posts behind that trend."
        ]
      },
      {
        id: "pillar-viral",
        num: "2.3",
        title: "Pillar 2: Viral Posts & Breakout Stories",
        purpose: "Isolate individual breakout posts that are gaining massive views, shares, and high engagement across all networks.",
        whyItIsThere: "While Trending Topics looks at broad subjects, Viral Posts pinpoints the exact single posts, tweets, or videos that are breaking through typical reach algorithms and capturing millions of viewers.",
        content: [
          {
            type: "image",
            src: "/social-app/help/viral-posts.png",
            caption: "Figure 2.3: Viral Posts Telemetry displaying Breakout Posts, Amplification Multipliers, and Telemetry Table",
            alt: "Viral Posts Interface Preview"
          },
          "1. What is shown on this screen:",
          "• In Viral Posts, we show individual breakout posts with verified reach, original text, and live engagement numbers.",
          "• Each post card highlights the platform (e.g. TikTok, Facebook, YouTube), publication date, author handle, total engagement count, and an amplification multiplier.",
          "",
          "2. How to use the filters:",
          "• DATE RANGE: Pick 'Last 1d', 'Last 7d', 'Last 14d', 'Last 30d', or enter custom dates.",
          "• Platform dropdown: Filter for viral posts from a single network or all platforms.",
          "• Keyword search: Search for specific keywords inside the viral posts.",
          "• RANK BY: Choose between 'Views' (ranks by total raw view count) or 'Viral ranking' (ranks by how much the post outperformed normal expectations).",
          "• THRESHOLD: Select 'Viral breakout (Top 10% / P ≥ 0.80)' to see only the highest impact posts, or 'All posts' to see all ranked content.",
          "• RETWEETS: Choose 'Include' or 'Original only' to separate original broadcasts from reposts.",
          "",
          "3. What the Table and Metrics show:"
        ],
        table: {
          headers: ["Metric / Column", "Meaning", "Interpretation"],
          rows: [
            ["Platform Badge", "Social media platform where post was published", "Identifies whether the post is on TikTok, YouTube, Facebook, X, etc."],
            ["Engagement Count", "Total combined user reactions (likes, shares, comments, views)", "Shows total audience interaction volume (e.g. 137,636 engagement)."],
            ["Amplification Multiplier", "How much higher engagement is compared to author average", "Example: 'amplification 917.5x' means this post received over 900 times more reach than usual."],
            ["Virality Percentile", "Statistical percentile rank among all monitored posts", "'Top 10%' means the post is in the top 10 percent highest performing tier of all collected content."],
            ["Open Source (↗)", "Direct link to original online post", "Clicking this opens the live post in its native app/browser."],
            ["Inspect Post", "Detailed analysis view", "Clicking this opens the full NLP classification and entity breakdown for this post."]
          ]
        },
        howToUse: [
          "1. Select 'Last 7d' and keep 'Viral ranking' enabled to see genuine algorithmic breakouts.",
          "2. Review the top cards to read the text of the viral stories.",
          "3. Click 'Open source' to view the post directly on the platform, or 'Inspect Post' to see detailed metrics."
        ]
      },
      {
        id: "pillar-cross-platform",
        num: "2.4",
        title: "Pillar 3: Cross-Platform Spread & Story Movement",
        purpose: "Track news stories that are spreading across multiple different social media platforms.",
        whyItIsThere: "Important news and coordinated narratives rarely stay on just one network. A story might start as a video on TikTok or Telegram, then get copied onto X, and finally appear in YouTube commentary. Cross-Platform Spread traces this path.",
        content: [
          {
            type: "image",
            src: "/social-app/help/cross-platform-spread.png",
            caption: "Figure 2.4: Cross-Platform Spread Console tracking multi-network stories and propagation speed",
            alt: "Cross-Platform Spread Interface Preview"
          },
          "1. What is shown on this screen:",
          "• In Cross-Platform Spread, we show stories that have jumped across 2 or more distinct platforms.",
          "• Each story card shows the headline, the platforms involved (e.g., Facebook + TikTok, or TikTok + YouTube), the spread time in hours, and the earliest platform where it was first spotted.",
          "",
          "2. How to use the filters:",
          "• SPREAD TYPE buttons:",
          "  - 'Same text': Finds identical text copied across platforms (indicates exact copy-pasting or automated syndication).",
          "  - 'Similar meaning': Uses AI embeddings to detect stories discussing the same event even if different words or languages are used.",
          "  - 'Shared links': Finds identical web links or video URLs posted across different networks.",
          "• DATE RANGE: Select your preferred time window.",
          "• All platforms & Show count: Filter by platform combination and change how many stories are shown.",
          "",
          "3. What the Story Cards show:"
        ],
        table: {
          headers: ["Card Element", "What It Shows", "How to Use It"],
          rows: [
            ["Story Title (#1, #2, #3)", "Headline or excerpt representing the story cluster", "Summarizes the main news claim spreading across platforms."],
            ["Platforms Badge", "Number of different networks where story appeared", "Example: '2 Platforms' with badges showing TikTok, YouTube, or Facebook."],
            ["Spread Duration", "Time elapsed between first post and subsequent platforms", "Example: 'Spread: 0.4 hrs' shows the story jumped networks in under 30 minutes."],
            ["Earliest Origin", "The first platform that posted the story", "Example: 'Earliest: tiktok' reveals where the story started."],
            ["Match Mode", "How the posts were matched", "Shows 'Match: Exact Text' or 'Match: Similar Meaning'."],
            ["Inspect Posts", "Detailed chronological list of posts", "Click to see all individual posts ordered by timestamp across all platforms."]
          ]
        },
        howToUse: [
          "1. Select 'Same text' to look for exact copy-paste message syndication.",
          "2. Select 'Similar meaning' to see broader news coverage across multiple languages.",
          "3. Check the 'Earliest' badge to see where the story originally surfaced.",
          "4. Click 'Inspect Posts' to see the full list of matching posts."
        ]
      },
      {
        id: "pillar-sentiment",
        num: "2.5",
        title: "Pillar 4: Sentiment & Audience Reactions",
        purpose: "Show the emotional tone of news posts and the public audience reactions.",
        whyItIsThere: "Looking only at the post count does not tell you if people support or oppose an issue. This tab shows whether posts are positive, neutral, or negative, and compares what authors say against how comment sections react.",
        content: [
          {
            type: "image",
            src: "/social-app/help/sentiment-audience.png",
            caption: "Figure 2.5: Sentiment & Audience Stream showing Positive, Neutral, and Negative Post Streams",
            alt: "Sentiment and Audience Interface Preview"
          },
          "1. What is shown on this screen:",
          "• In Sentiment & Audience, we show three side-by-side columns: Positive Posts (green), Neutral Posts (blue/gray), and Negative Posts (red).",
          "• Each post card displays the source channel, the numerical sentiment score (-1.00 to +1.00), a short excerpt with translation, and a clear 'Tag Rationale' explaining why the AI scored it this way.",
          "",
          "2. How to use the filters:",
          "• SENTIMENT VIEW:",
          "  - 'Post Tone (Authors)': Shows the sentiment of the person or news channel who wrote the post.",
          "  - 'Audience Reaction (Comments & Replies)': Shows the aggregated sentiment of the users commenting under the post.",
          "• DATE RANGE: Select Last 1d, Last 7d, Last 14d, Last 30d, or custom dates.",
          "• Security theme & Subtopic: Filter sentiment for a specific topic (e.g. Political & Governance).",
          "• Platform dropdown & Search: Filter for specific platforms or keywords.",
          "",
          "3. What the Columns and Cards show:"
        ],
        table: {
          headers: ["Column / Card Item", "Score Range", "Meaning"],
          rows: [
            ["Positive Posts", "Score > +0.15", "Posts expressing favorable, supportive, or constructive statements."],
            ["Neutral Posts", "-0.15 to +0.15", "Objective, factual news reporting or balanced informational statements without strong emotional polarity."],
            ["Negative Posts", "Score < -0.15", "Posts expressing critical, confrontational, alarmist, or hostile commentary."],
            ["Tag Rationale", "Text note on card", "Explains the exact reason the AI assigned that score (e.g. 'Favorable or supportive tone under D02' or 'Critical/confrontational tone detected in D01')."],
            ["Source (↗)", "Link", "Opens the original post online."]
          ]
        },
        howToUse: [
          "1. Select 'Post Tone (Authors)' to see how news publishers and influencers are phrasing their messages.",
          "2. Switch to 'Audience Reaction' to see how everyday readers are responding in the comments.",
          "3. Read the Tag Rationale on cards to quickly understand the sentiment classification."
        ]
      },
      {
        id: "pillar-entities",
        num: "2.6",
        title: "Pillar 5: Entity Tracking & Mention Catalog",
        purpose: "Show the most frequently mentioned people, locations, organizations, and events across all social news streams.",
        whyItIsThere: "Users need to know which specific leaders, cities, military organizations, and events are appearing most often across all news channels.",
        content: [
          {
            type: "image",
            src: "/social-app/help/entity-tracking.png",
            caption: "Figure 2.6: Global Intelligence Catalog across Persons, Locations, Organizations, and Events",
            alt: "Entity Tracking Interface Preview"
          },
          "1. What is shown on this screen:",
          "• In Entity Tracking, we show four organized categories of entities: Person (POI), Location (LOI), Organization (OOI), and Event / Incident (EOI).",
          "• Top statistics show the total tracked unique entities (e.g. 485,000+), monitored mentions (3.6M+), confidence floor, and active monitored streams.",
          "",
          "2. How to use the filters:",
          "• SUB-TABS: Switch between 'Global Intelligence Catalog', 'Threat Risk Profiling', 'My Watchlist', and 'Data Quality & Admin Audit'.",
          "• SEARCH ENTITY: Type any name (3 or more characters) to instantly search across all people, places, and organizations.",
          "• Category dropdown: Filter to show only Persons, Locations, Organizations, or Events.",
          "• Subcategory filter: Narrow down to Heads of State, Sovereign Nations, Defense Agencies, Military Exercises, etc.",
          "• Confidence Floor: Adjust the minimum certainty score (default is ≥ 40% / 0.40) to remove weak guesses.",
          "",
          "3. What the Entity Lists show:"
        ],
        table: {
          headers: ["Category", "Examples", "What the Entry Shows"],
          rows: [
            ["Person (POI)", "Political leaders, heads of state, public figures (e.g. Trump, Putin, Modi)", "Shows entity name, title/role, total mention count, and confidence percentage."],
            ["Location (LOI)", "Countries, cities, disputed territories, maritime regions (e.g. China, India, Iran, Pakistan)", "Shows location name, geographical type, and total mention volume."],
            ["Organization (OOI)", "Defense agencies, news conglomerates, corporations, coalitions (e.g. NATO, Times of India, BJP)", "Shows organization name, sector, and mention volume."],
            ["Event / Incident (EOI)", "Protests, summits, military exercises, natural disasters (e.g. protests, Operation Sindoor, summit)", "Shows event name, type, and total post mentions."],
            ["Star Icon (★)", "Interactive button", "Click the star next to any entity to add it to your personal Watchlist for quick tracking."],
            ["Flag Icon", "Interactive button", "Click to open risk indicators, sentiment breakdown, and recent trend chart for that entity."]
          ]
        },
        howToUse: [
          "1. Use the Search box to find any specific person, country, or organization.",
          "2. Click the Star icon (★) to save important entities to your personal Watchlist.",
          "3. Switch to 'Threat Risk Profiling' to view risk scores and negative sentiment spikes for tracked entities."
        ]
      }
    ]
  },
  {
    id: "post-viewer",
    num: "3",
    title: "Post Viewer & Intelligence Feed",
    badge: "GLOBAL DATA LAKE",
    subsections: [
      {
        id: "post-viewer-why",
        num: "3.1",
        title: "What is Post Viewer",
        purpose: "Provide a comprehensive search engine across 2,500,000+ social records with full translations and engagement numbers.",
        whyItIsThere: "While the Social Signal tabs give you high-level summaries and charts, users often need to read the exact text of posts, search for specific phrases, or review foreign translations.",
        content: [
          {
            type: "image",
            src: "/social-app/help/post-viewer.png",
            caption: "Figure 3.1: Post Viewer showing Multi-Dimensional Filters and Dual-Language Post Cards",
            alt: "Post Viewer Interface Preview"
          },
          "In Post Viewer, every post is displayed with its platform, author handle, publication timestamp, original language text, and translated English text side by side."
        ]
      },
      {
        id: "multi-dim-filters",
        num: "3.2",
        title: "How to Use the Filters",
        purpose: "Explain all filter options in the left panel to easily find specific posts.",
        whyItIsThere: "With millions of posts in the database, users need flexible filters to quickly narrow down to the exact posts they need.",
        content: [
          "The left filter drawer provides the following controls:",
          "• SEARCH CONTENT: Type any word or phrase. Searches both original text and English translations.",
          "• PLATFORMS (All 23): Select all platforms or pick specific networks (e.g. TikTok, Reddit, Baidu Tieba).",
          "• CHANNELS: Filter by specific monitored Telegram channels, subreddits, or pages.",
          "• KEYWORDS / TOPICS: Select registered watchlist keywords.",
          "• PROFILES / HANDLES: Search for posts from specific author usernames or account IDs.",
          "• LANGUAGES: Filter by language (English, Chinese, Hindi, Urdu, Japanese, Bengali, Arabic, etc.).",
          "• DATE RANGE: Select starting and ending calendar dates.",
          "• Apply Filters & Reset All: Click 'Apply Filters' to run your search; click 'Reset All' to clear all filters."
        ]
      },
      {
        id: "intel-card-telemetry",
        num: "3.3",
        title: "What the Post Cards Show",
        purpose: "Explain what each piece of information on a post card represents.",
        whyItIsThere: "Standardizes posts from different networks into one clean, consistent layout.",
        content: [
          "Each post card contains:",
          "• Platform Icon & Origin Badge: Shows whether the post came from TikTok, Baidu Tieba, Telegram, X, YouTube, etc.",
          "• Author Handle & Post ID: Displays the author's public username and the unique database ID.",
          "• Detected Language Badge: Indicates the original language (e.g. Japanese, Chinese, Hindi).",
          "• Original Content: The exact native text captured when the post was collected.",
          "• English Translation: The AI translation of foreign posts into standard English.",
          "• Engagement Metrics: Shows counts for Likes, Shares / Reposts, Comments, and Views / Impressions.",
          "• Source Link (↗ Source): Opens the live post on the third-party platform.",
          "• Edit Translation Pencil (✎): Allows authorized users to refine the English translation text."
        ]
      },
      {
        id: "translation-editing",
        num: "3.4",
        title: "Editing Translations",
        purpose: "Allow users and analysts to correct machine translations for improved accuracy.",
        whyItIsThere: "Slang, regional dialects, or military abbreviations can sometimes be mistranslated by automated models. Users can save corrected translations directly.",
        howToUse: [
          "1. Click the Edit Pencil icon (✎) on the top right of the English Translation box.",
          "2. In the popup dialog, edit the English text to the correct phrasing.",
          "3. Click 'Save'. The corrected text is saved immediately in the database and visible to all users."
        ]
      }
    ]
  },
  {
    id: "data-dashboard",
    num: "4",
    title: "Data Dashboard & System Status",
    badge: "INFRASTRUCTURE HEALTH",
    subsections: [
      {
        id: "dashboard-why",
        num: "4.1",
        title: "What is Data Dashboard",
        purpose: "Provide users and administrators with real-time status of data scrapers and translation pipelines.",
        whyItIsThere: "Users need to know that data is fresh and that scraping services are running normally without errors.",
        content: [
          {
            type: "image",
            src: "/social-app/help/data-dashboard.png",
            caption: "Figure 4.1: Data Dashboard showing Top KPIs, 3-Stage Pipeline Logs, and Platform Status Grid",
            alt: "Data Dashboard Interface Preview"
          }
        ]
      },
      {
        id: "operational-overview",
        num: "4.2",
        title: "System Metrics & Platform Health",
        purpose: "Explain the top metric cards on the dashboard.",
        whyItIsThere: "Gives an instant summary of overall ingestion health.",
        content: [
          "Top KPI Cards:",
          "• Platforms: Total number of active platforms being scraped (e.g., 21 active platforms).",
          "• Pipelines: Total number of automated background scraping tasks (e.g., 29 monitoring services).",
          "• Successful: Pipelines that completed their runs normally with healthy data.",
          "• Partial: Pipelines that completed with warnings (e.g. rate-limit retries).",
          "• Running: Pipelines actively executing right now."
        ]
      },
      {
        id: "pipeline-execution-log",
        num: "4.3",
        title: "3-Stage Processing Pipeline",
        purpose: "Explain the 3 sequential steps that transform raw posts into searchable intelligence.",
        whyItIsThere: "Shows how long each stage took and which stage is currently executing.",
        content: [
          "The 3 Processing Stages:",
          "1. STAGE 1 — Data Scraping: Connectors collect posts, images, and video links from each platform (~30-40 minutes).",
          "2. STAGE 2 — Translation: Non-English posts are translated into English by neural machine translation.",
          "3. STAGE 3 — Embedding: Translated posts are processed through AI embedding models to enable semantic similarity and cross-platform matching."
        ]
      },
      {
        id: "system-status-grid",
        num: "4.4",
        title: "Platform Scraper Status Grid",
        purpose: "Show the current health status of each individual social media scraper.",
        whyItIsThere: "Allows administrators and users to see if any specific platform scraper is experiencing issues.",
        content: [
          "Status Colors:",
          "• Green (Successful): Platform scraper is running normally at 100% capacity.",
          "• Purple/Amber (Partial Success): Scraper encountered minor rate-limiting or retry delays.",
          "• Red (Failed): Scraper encountered an error and requires administrator attention.",
          "Monitored platforms include YouTube, LinkedIn, Snapchat, Instagram, Facebook, Reddit, Pinterest, Telegram, WhatsApp, Twitter (X), Mastodon, TikTok, Truth Social, Baidu Image, Baidu Video, Baidu Tieba, Discord, Weibo, ChirpWire, Element, Rocket.Chat, Truecaller, and WeChat."
        ]
      },
      {
        id: "translation-stats",
        num: "4.5",
        title: "Translation Statistics",
        purpose: "View throughput, word counts, and language distribution across translation jobs.",
        whyItIsThere: "Clicking the 'Translation Statistics' button at the top right of the dashboard opens detailed metrics on translation performance."
      }
    ]
  },
  {
    id: "platforms-catalogue",
    num: "5",
    title: "Monitored Platforms Catalogue",
    badge: "21+ ACTIVE CONNECTORS",
    subsections: [
      {
        id: "ecosystem-overview",
        num: "5.1",
        title: "Supported Social Platforms (21+ Networks)",
        purpose: "List all supported social media networks and their primary monitoring focus.",
        whyItIsThere: "Different discussions happen on different platforms. This table summarizes where each type of news is collected.",
        table: {
          headers: ["Platform Group", "Monitored Networks", "Coverage Focus"],
          rows: [
            ["Global Mainstream", "YouTube, Facebook, Instagram, Reddit, LinkedIn, Pinterest, Snapchat, X (Twitter)", "Broad public sentiment, mainstream news reporting, influencer discussions"],
            ["Messaging Channels", "Telegram, WhatsApp Channels", "Direct broadcast announcements, official and community channels"],
            ["East Asian Platforms", "Baidu Tieba, Baidu Video, Baidu Image, Weibo, TikTok, WeChat", "Regional news, East Asian public forums, official accounts, video channels"],
            ["Alternative & Community", "Truth Social, Mastodon, ChirpWire, Discord, Element, Rocket.Chat, Truecaller", "Open-source forums, community discussions, decentralized channels, phone lookup intelligence"]
          ]
        }
      },
      {
        id: "sub-modules-arch",
        num: "5.2",
        title: "Platform Sub-Menu Pages",
        purpose: "Explain the sub-pages available under each platform in the left sidebar.",
        whyItIsThere: "Clicking any platform in the sidebar opens sub-pages tailored to that network.",
        content: [
          "Each platform sub-menu contains:",
          "• Overview: Total posts collected, channels monitored, and keyword hit counts.",
          "• Pipelines: List of active scraping tasks for that platform and last execution time.",
          "• Keywords / Topics: Manage target keywords tracked on that network.",
          "• Channels / Profiles: View registered accounts, groups, or channels being monitored.",
          "• Logs: Detailed technical execution logs for troubleshooting scraper connections."
        ]
      }
    ]
  },
  {
    id: "analyst-playbooks",
    num: "6",
    title: "Step-by-Step User Workflows",
    badge: "USER WORKFLOWS",
    subsections: [
      {
        id: "playbook-disinfo",
        num: "6.1",
        title: "Workflow 1: Tracking a Breaking News Story",
        purpose: "Step-by-step guide to discovering and reviewing a rapidly breaking news trend.",
        howToUse: [
          "Step 1: Open Social Analytics → Trending Topics. Look at the top 'Why these are trending' cards for high Emergence scores (e.g. > 2.0).",
          "Step 2: Check the Growth percentage (+41.8%) and stage ('rising').",
          "Step 3: Click 'Inspect Posts' on that topic to open all matching source posts in Post Viewer.",
          "Step 4: Read the English translations and review the engagement metrics to evaluate the story."
        ]
      },
      {
        id: "playbook-crossplatform",
        num: "6.2",
        title: "Workflow 2: Checking Cross-Platform Spread",
        purpose: "Step-by-step guide to checking how a story moved across different apps.",
        howToUse: [
          "Step 1: Go to Social Analytics → Cross-Platform Spread.",
          "Step 2: Choose 'Same text' to find copy-paste posts, or 'Similar meaning' for stories on the same topic.",
          "Step 3: Check 'Earliest' to see which platform first broke the story and 'Spread' to see how fast it propagated.",
          "Step 4: Click 'Inspect Posts' to see the chronological list of posts across all platforms."
        ]
      },
      {
        id: "playbook-entity-risk",
        num: "6.3",
        title: "Workflow 3: Monitoring Key People & Places",
        purpose: "Step-by-step guide to tracking prominent individuals, countries, or organizations.",
        howToUse: [
          "Step 1: Go to Social Analytics → Entity Tracking.",
          "Step 2: In the search box, type the name of the person or location (e.g. 'Trump', 'India', 'NATO').",
          "Step 3: Click the Star icon (★) to add that entity to 'My Watchlist'.",
          "Step 4: Review mention counts and confidence percentages."
        ]
      },
      {
        id: "playbook-diagnostics",
        num: "6.4",
        title: "Workflow 4: Verifying System Health",
        purpose: "Step-by-step guide to checking that data collection is up to date.",
        howToUse: [
          "Step 1: Click Data Dashboard in the left sidebar.",
          "Step 2: Verify that the 'Active Platforms' shows 21 and 'Successful' shows healthy pipelines.",
          "Step 3: In the Pipeline Execution Log, confirm that Stage 1 Scraping, Stage 2 Translation, and Stage 3 Embedding are completing.",
          "Step 4: If any platform shows Partial or Failed status, click on that platform in the sidebar to review its scraper logs."
        ]
      }
    ]
  }
];
