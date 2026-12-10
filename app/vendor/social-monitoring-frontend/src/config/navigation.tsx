import SmartDisplayRoundedIcon from "@mui/icons-material/SmartDisplayRounded";
import RedditIcon from "@mui/icons-material/Reddit";
import LinkedInIcon from "@mui/icons-material/LinkedIn";
import PinterestIcon from "@mui/icons-material/Pinterest";
import Facebook from "@mui/icons-material/Facebook";
import Instagram from "@mui/icons-material/Instagram";
import Telegram from "@mui/icons-material/Telegram";
import MusicVideoRoundedIcon from "@mui/icons-material/MusicVideoRounded";
import ChatBubbleRoundedIcon from "@mui/icons-material/ChatBubbleRounded";
import CameraAltRoundedIcon from "@mui/icons-material/CameraAltRounded";
import XIcon from "@mui/icons-material/X";
import LanguageRoundedIcon from "@mui/icons-material/LanguageRounded";
import WavesRoundedIcon from "@mui/icons-material/WavesRounded";
import CampaignRoundedIcon from "@mui/icons-material/CampaignRounded";
import HubRoundedIcon from "@mui/icons-material/HubRounded";
import MeetingRoomRoundedIcon from "@mui/icons-material/MeetingRoomRounded";
import RocketLaunchRoundedIcon from "@mui/icons-material/RocketLaunchRounded";
import SportsEsportsRoundedIcon from "@mui/icons-material/SportsEsportsRounded";
import CallRoundedIcon from "@mui/icons-material/CallRounded";
import PhoneRoundedIcon from "@mui/icons-material/PhoneRounded";
import { WhatsApp, type SvgIconComponent } from "@mui/icons-material";

import DashboardRoundedIcon from "@mui/icons-material/DashboardRounded";
import SpeedRoundedIcon from "@mui/icons-material/SpeedRounded";
import StorageRoundedIcon from "@mui/icons-material/StorageRounded";
import KeyRoundedIcon from "@mui/icons-material/KeyRounded";
import GroupRoundedIcon from "@mui/icons-material/GroupRounded";
import ArticleRoundedIcon from "@mui/icons-material/ArticleRounded";
import BarChartRoundedIcon from "@mui/icons-material/BarChartRounded";
import TagRoundedIcon from "@mui/icons-material/TagRounded";
import PersonRoundedIcon from "@mui/icons-material/PersonRounded";
import DynamicFeedRoundedIcon from "@mui/icons-material/DynamicFeedRounded";
import InsightsRoundedIcon from "@mui/icons-material/InsightsRounded";
import HelpOutlineRoundedIcon from "@mui/icons-material/HelpOutlineRounded";

export interface NavigationItem {
    label: string;
    icon: SvgIconComponent;
    path?: string;
    active?: boolean;
    indent?: number;
    badge?: string;
    children?: NavigationItem[];
}

export const platformList: NavigationItem[] = [
    // YouTube
    {
        label: "YouTube",
        icon: SmartDisplayRoundedIcon,
        path: "/youtube",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/youtube" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/youtube/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/youtube/keywords" },
            { label: "Channels", icon: GroupRoundedIcon, path: "/youtube/channels" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/youtube/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/youtube/statistics" },
        ],
    },
    // Reddit
    {
        label: "Reddit",
        icon: RedditIcon,
        path: "/reddit",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/reddit" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/reddit/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/reddit/keywords" },
            { label: "Hashtags", icon: TagRoundedIcon, path: "/reddit/hashtags" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/reddit/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/reddit/statistics" },
        ],
    },
    // Facebook
    {
        label: "Facebook",
        icon: Facebook,
        path: "/facebook",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/facebook" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/facebook/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/facebook/keywords" },
            { label: "Profiles", icon: PersonRoundedIcon, path: "/facebook/profiles" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/facebook/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/facebook/statistics" },
        ],
    },
    // Instagram
    {
        label: "Instagram",
        icon: Instagram,
        path: "/instagram",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/instagram" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/instagram/pipelines" },
            { label: "Hashtags", icon: TagRoundedIcon, path: "/instagram/hashtags" },
            { label: "Profiles", icon: PersonRoundedIcon, path: "/instagram/profiles" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/instagram/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/instagram/statistics" },
        ],
    },
    // LinkedIn
    {
        label: "LinkedIn",
        icon: LinkedInIcon,
        path: "/linkedin",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/linkedin" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/linkedin/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/linkedin/keywords" },
            { label: "Sources", icon: GroupRoundedIcon, path: "/linkedin/sources" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/linkedin/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/linkedin/statistics" },
        ],
    },
    // Pinterest
    {
        label: "Pinterest",
        icon: PinterestIcon,
        path: "/pinterest",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/pinterest" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/pinterest/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/pinterest/keywords" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/pinterest/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/pinterest/statistics" },
        ],
    },
    // Snapchat
    {
        label: "Snapchat",
        icon: CameraAltRoundedIcon,
        path: "/snapchat",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/snapchat" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/snapchat/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/snapchat/keywords" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/snapchat/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/snapchat/statistics" },
        ],
    },
    // Telegram
    {
        label: "Telegram",
        icon: Telegram,
        path: "/telegram",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/telegram" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/telegram/pipelines" },
            { label: "Channels", icon: GroupRoundedIcon, path: "/telegram/channels" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/telegram/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/telegram/statistics" },
        ],
    },
    // WhatsApp
    {
        label: "WhatsApp",
        icon: WhatsApp,
        path: "/whatsapp",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/whatsapp" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/whatsapp/pipelines" },
            { label: "Channels", icon: GroupRoundedIcon, path: "/whatsapp/channels" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/whatsapp/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/whatsapp/statistics" },
        ],
    },
    // Mastodon
    {
        label: "Mastodon",
        icon: ChatBubbleRoundedIcon,
        path: "/mastodon",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/mastodon" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/mastodon/pipelines" },
            { label: "Hashtags", icon: TagRoundedIcon, path: "/mastodon/hashtags" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/mastodon/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/mastodon/statistics" },
        ],
    },
    // X / Twitter
    {
        label: "X / Twitter",
        icon: XIcon,
        path: "/twitter",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/twitter" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/twitter/pipelines" },
            { label: "Profiles", icon: PersonRoundedIcon, path: "/twitter/profiles" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/twitter/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/twitter/statistics" },
        ],
    },
    // TikTok
    {
        label: "TikTok",
        icon: MusicVideoRoundedIcon,
        path: "/tiktok",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/tiktok" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/tiktok/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/tiktok/keywords" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/tiktok/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/tiktok/statistics" },
        ],
    },
    // Baidu Tieba
    {
        label: "Baidu Tieba",
        icon: LanguageRoundedIcon,
        path: "/baidu-tieba",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/baidu-tieba" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/baidu-tieba/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/baidu-tieba/keywords" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/baidu-tieba/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/baidu-tieba/statistics" },
        ],
    },
    // Baidu Video
    {
        label: "Baidu Video",
        icon: SmartDisplayRoundedIcon,
        path: "/baidu-video",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/baidu-video" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/baidu-video/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/baidu-video/keywords" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/baidu-video/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/baidu-video/statistics" },
        ],
    },
    // Baidu Image
    {
        label: "Baidu Image",
        icon: LanguageRoundedIcon,
        path: "/baidu-image",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/baidu-image" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/baidu-image/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/baidu-image/keywords" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/baidu-image/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/baidu-image/statistics" },
        ],
    },
    // Truth Social
    {
        label: "Truth Social",
        icon: ChatBubbleRoundedIcon,
        path: "/truthsocial",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/truthsocial" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/truthsocial/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/truthsocial/keywords" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/truthsocial/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/truthsocial/statistics" },
        ],
    },
    // Weibo
    {
        label: "Weibo",
        icon: WavesRoundedIcon,
        path: "/weibo",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/weibo" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/weibo/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/weibo/keywords" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/weibo/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/weibo/statistics" },
        ],
    },
    // ChirpWire
    {
        label: "ChirpWire",
        icon: CampaignRoundedIcon,
        path: "/chirpwire",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/chirpwire" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/chirpwire/pipelines" },
            { label: "Hashtags", icon: TagRoundedIcon, path: "/chirpwire/hashtags" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/chirpwire/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/chirpwire/statistics" },
        ],
    },
    // Discord
    {
        label: "Discord",
        icon: SportsEsportsRoundedIcon,
        path: "/discord",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/discord" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/discord/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/discord/keywords" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/discord/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/discord/statistics" },
        ],
    },
    // Element
    {
        label: "Element",
        icon: HubRoundedIcon,
        path: "/element",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/element" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/element/pipelines" },
            { label: "Rooms", icon: MeetingRoomRoundedIcon, path: "/element/rooms" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/element/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/element/statistics" },
        ],
    },
    // Rocket.Chat
    {
        label: "Rocket.Chat",
        icon: RocketLaunchRoundedIcon,
        path: "/rocket-chat",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/rocket-chat" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/rocket-chat/pipelines" },
            { label: "Channels", icon: GroupRoundedIcon, path: "/rocket-chat/channels" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/rocket-chat/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/rocket-chat/statistics" },
        ],
    },
    // Truecaller
    {
        label: "Truecaller",
        icon: CallRoundedIcon,
        path: "/truecaller",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/truecaller" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/truecaller/pipelines" },
            { label: "Phone Numbers", icon: PhoneRoundedIcon, path: "/truecaller/phone-numbers" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/truecaller/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/truecaller/statistics" },
        ],
    },
    // WeChat
    {
        label: "WeChat",
        icon: ChatBubbleRoundedIcon,
        path: "/wechat",
        children: [
            { label: "Overview", icon: DashboardRoundedIcon, path: "/wechat" },
            { label: "Pipelines", icon: StorageRoundedIcon, path: "/wechat/pipelines" },
            { label: "Keywords", icon: KeyRoundedIcon, path: "/wechat/keywords" },
            { label: "Logs", icon: ArticleRoundedIcon, path: "/wechat/logs" },
            { label: "Statistics", icon: BarChartRoundedIcon, path: "/wechat/statistics" },
        ],
    },
].sort((a, b) => a.label.localeCompare(b.label, undefined, { sensitivity: "base" }));

export const mainNavigation: NavigationItem[] = [
    // 1. Social Analytics (Default view)
    {
        label: "Social Analytics",
        icon: InsightsRoundedIcon,
        path: "/social-analytics",
    },
    // 2. Post Viewer
    {
        label: "Post Viewer",
        icon: DynamicFeedRoundedIcon,
        path: "/post-viewer",
    },
    // 3. Data Dashboard (containing Overview and Platforms)
    {
        label: "Data Dashboard",
        icon: DashboardRoundedIcon,
        children: [
            {
                label: "Overview",
                icon: SpeedRoundedIcon,
                path: "/dashboard",
                indent: 1,
            },
            {
                label: "Platforms",
                icon: HubRoundedIcon,
                indent: 1,
                children: platformList,
            },
        ],
    },
];

// Settings is managed centrally in the main Fortress Platform.
export const bottomNavigation: NavigationItem[] = [
    // Help is deliberately the LAST navigation item.
    {
        label: "Help",
        icon: HelpOutlineRoundedIcon,
        path: "/help",
    },
];
