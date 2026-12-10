import { useEffect } from "react";
import {
    Routes,
    Route,
    Navigate,
} from "react-router-dom";

import AppLayout from "../layouts/AppLayout/AppLayout";

import RequireAuth from "./RequireAuth";
import RequireAdmin from "./RequireAdmin";

import LoginPage from "../pages/Login/LoginPage";

import PostViewerPage from "../pages/PostViewer/PostViewerPage";
import SocialAnalyticsPage from "../pages/SocialAnalytics/SocialAnalyticsPage";
import HelpPage from "../pages/Help/HelpPage";

import OverviewPage from "../pages/Overview/OverviewPage";
import DashboardPage from "../pages/Dashboard/DashboardPage";
import PipelinesPage from "../pages/Pipelines/PipelinesPage";
import KeywordsPage from "../pages/Keywords/KeywordsPage";
import ChannelsPage from "../pages/Channels/ChannelsPage";
import LogsPage from "../pages/Logs/LogsPage";
import StatisticsPage from "../pages/Statistics/StatisticsPage";

import LinkedInOverviewPage from "../pages/LinkedIn/LinkedInOverviewPage";
import LinkedInPipelinesPage from "../pages/LinkedIn/LinkedInPipelinesPage";
import LinkedInKeywordsPage from "../pages/LinkedIn/LinkedInKeywordsPage";
import LinkedInSourcesPage from "../pages/LinkedIn/LinkedInSourcesPage";
import LinkedInLogsPage from "../pages/LinkedIn/LinkedInLogsPage";
import LinkedInStatisticsPage from "../pages/LinkedIn/LinkedInStatisticsPage";

import SnapchatOverviewPage from "../pages/SnapChat/SnapchatOverviewPage";
import SnapchatPipelinesPage from "../pages/SnapChat/SnapchatPipelinesPage";
import SnapchatKeywordsPage from "../pages/SnapChat/SnapchatKeywordsPage";
import SnapchatLogsPage from "../pages/SnapChat/SnapchatLogsPage";
import SnapchatStatisticsPage from "../pages/SnapChat/SnapchatStatisticsPage";

import TelegramOverviewPage from "../pages/Telegram/TelegramOverviewPage";
import TelegramPipelinesPage from "../pages/Telegram/TelegramPipelinesPage";
import TelegramChannelsPage from "../pages/Telegram/TelegramChannelsPage";
import TelegramLogsPage from "../pages/Telegram/TelegramLogsPage";
import TelegramStatisticsPage from "../pages/Telegram/TelegramStatisticsPage";

import InstagramOverviewPage from "../pages/Instagram/InstagramOverviewPage";
import InstagramPipelinesPage from "../pages/Instagram/InstagramPipelinesPage";
import InstagramHashtagsPage from "../pages/Instagram/InstagramHashtagsPage";
import InstagramProfilesPage from "../pages/Instagram/InstagramProfilesPage";
import InstagramLogsPage from "../pages/Instagram/InstagramLogsPage";
import InstagramStatisticsPage from "../pages/Instagram/InstagramStatisticsPage";

import FacebookOverviewPage from "../pages/Facebook/FacebookOverviewPage";
import FacebookPipelinesPage from "../pages/Facebook/FacebookPipelinesPage";
import FacebookKeywordsPage from "../pages/Facebook/FacebookKeywordsPage";
import FacebookProfilesPage from "../pages/Facebook/FacebookProfilesPage";
import FacebookLogsPage from "../pages/Facebook/FacebookLogsPage";
import FacebookStatisticsPage from "../pages/Facebook/FacebookStatisticsPage";

import WhatsAppOverviewPage from "../pages/WhatsApp/WhatsAppOverviewPage";
import WhatsAppPipelinesPage from "../pages/WhatsApp/WhatsAppPipelinesPage";
import WhatsAppChannelsPage from "../pages/WhatsApp/WhatsAppChannelsPage";
import WhatsAppLogsPage from "../pages/WhatsApp/WhatsAppLogsPage";
import WhatsAppStatisticsPage from "../pages/WhatsApp/WhatsAppStatisticsPage";

import RedditOverviewPage from "../pages/Reddit/RedditOverviewPage";
import RedditPipelinesPage from "../pages/Reddit/RedditPipelinesPage";
import RedditHashtagsPage from "../pages/Reddit/RedditHashtagsPage";
import RedditKeywordsPage from "../pages/Reddit/RedditKeywordsPage";
import RedditLogsPage from "../pages/Reddit/RedditLogsPage";
import RedditStatisticsPage from "../pages/Reddit/RedditStatisticsPage";

import PinterestOverviewPage from "../pages/Pinterest/PinterestOverviewPage";
import PinterestPipelinesPage from "../pages/Pinterest/PinterestPipelinesPage";
import PinterestKeywordsPage from "../pages/Pinterest/PinterestKeywordsPage";
import PinterestLogsPage from "../pages/Pinterest/PinterestLogsPage";
import PinterestStatisticsPage from "../pages/Pinterest/PinterestStatisticsPage";

import MastodonOverviewPage from "../pages/Mastodon/MastodonOverviewPage";
import MastodonPipelinesPage from "../pages/Mastodon/MastodonPipelinesPage";
import MastodonHashtagsPage from "../pages/Mastodon/MastodonHashtagsPage";
import MastodonLogsPage from "../pages/Mastodon/MastodonLogsPage";
import MastodonStatisticsPage from "../pages/Mastodon/MastodonStatisticsPage";

import TwitterOverviewPage from "../pages/Twitter/TwitterOverviewPage";
import TwitterPipelinesPage from "../pages/Twitter/TwitterPipelinesPage";
import TwitterProfilesPage from "../pages/Twitter/TwitterProfilesPage";
import TwitterLogsPage from "../pages/Twitter/TwitterLogsPage";
import TwitterStatisticsPage from "../pages/Twitter/TwitterStatisticsPage";

import TruthSocialOverviewPage from "../pages/TruthSocial/TruthSocialOverviewPage";
import TruthSocialPipelinesPage from "../pages/TruthSocial/TruthSocialPipelinesPage";
import TruthSocialKeywordsPage from "../pages/TruthSocial/TruthSocialKeywordsPage";
import TruthSocialLogsPage from "../pages/TruthSocial/TruthSocialLogsPage";
import TruthSocialStatisticsPage from "../pages/TruthSocial/TruthSocialStatisticsPage";

import WeiboOverviewPage from "../pages/Weibo/WeiboOverviewPage";
import WeiboPipelinesPage from "../pages/Weibo/WeiboPipelinesPage";
import WeiboKeywordsPage from "../pages/Weibo/WeiboKeywordsPage";
import WeiboLogsPage from "../pages/Weibo/WeiboLogsPage";
import WeiboStatisticsPage from "../pages/Weibo/WeiboStatisticsPage";
import ChirpwireOverviewPage from "../pages/ChirpWire/ChirpwireOverviewPage";
import ChirpwirePipelinesPage from "../pages/ChirpWire/ChirpwirePipelinesPage";
import ChirpwireHashtagsPage from "../pages/ChirpWire/ChirpwireHashtagsPage";
import ChirpwireLogsPage from "../pages/ChirpWire/ChirpwireLogsPage";
import ChirpwireStatisticsPage from "../pages/ChirpWire/ChirpwireStatisticsPage";

import TikTokOverviewPage from "../pages/TikTok/TikTokOverviewPage";

/* Discord */
import DiscordOverviewPage from "../pages/Discord/DiscordOverviewPage";
import DiscordPipelinesPage from "../pages/Discord/DiscordPipelinesPage";
import DiscordKeywordsPage from "../pages/Discord/DiscordKeywordsPage";
import DiscordLogsPage from "../pages/Discord/DiscordLogsPage";
import DiscordStatisticsPage from "../pages/Discord/DiscordStatisticsPage";
import TikTokPipelinesPage from "../pages/TikTok/TikTokPipelinesPage";
import TikTokKeywordsPage from "../pages/TikTok/TikTokKeywordsPage";
import TikTokLogsPage from "../pages/TikTok/TikTokLogsPage";
import TikTokStatisticsPage from "../pages/TikTok/TikTokStatisticsPage";

/* Baidu Tieba */
import BaiduTiebaOverviewPage from "../pages/baiduTieba/BaiduTiebaOverviewPage";
import BaiduTiebaPipelinesPage from "../pages/baiduTieba/BaiduTiebaPipelinesPage";
import BaiduTiebaKeywordsPage from "../pages/baiduTieba/BaiduTiebaKeywordsPage";
import BaiduTiebaLogsPage from "../pages/baiduTieba/BaiduTiebaLogsPage";
import BaiduTiebaStatisticsPage from "../pages/baiduTieba/BaiduTiebaStatisticsPage";

/* Baidu Video */
import BaiduVideoOverviewPage from "../pages/baiduVideo/BaiduVideoOverviewPage";
import BaiduVideoPipelinesPage from "../pages/baiduVideo/BaiduVideoPipelinesPage";
import BaiduVideoKeywordsPage from "../pages/baiduVideo/BaiduVideoKeywordsPage";
import BaiduVideoLogsPage from "../pages/baiduVideo/BaiduVideoLogsPage";
import BaiduVideoStatisticsPage from "../pages/baiduVideo/BaiduVideoStatisticsPage";

/* Baidu Image */
import BaiduImageOverviewPage from "../pages/baiduImage/BaiduImageOverviewPage";
import BaiduImagePipelinesPage from "../pages/baiduImage/BaiduImagePipelinesPage";
import BaiduImageKeywordsPage from "../pages/baiduImage/BaiduImageKeywordsPage";
import BaiduImageLogsPage from "../pages/baiduImage/BaiduImageLogsPage";
import BaiduImageStatisticsPage from "../pages/baiduImage/BaiduImageStatisticsPage";

/* Element */
import ElementOverviewPage from "../pages/element/ElementOverviewPage";
import ElementPipelinesPage from "../pages/element/ElementPipelinesPage";
import ElementRoomsPage from "../pages/element/ElementRoomsPage";
import ElementLogsPage from "../pages/element/ElementLogsPage";
import ElementStatisticsPage from "../pages/element/ElementStatisticsPage";

/* Rocket.Chat */
import RocketChatOverviewPage from "../pages/rocketChat/RocketChatOverviewPage";
import RocketChatPipelinesPage from "../pages/rocketChat/RocketChatPipelinesPage";
import RocketChatChannelsPage from "../pages/rocketChat/RocketChatChannelsPage";
import RocketChatLogsPage from "../pages/rocketChat/RocketChatLogsPage";
import RocketChatStatisticsPage from "../pages/rocketChat/RocketChatStatisticsPage";

/* Truecaller */
import TruecallerOverviewPage from "../pages/truecaller/TruecallerOverviewPage";
import TruecallerPipelinesPage from "../pages/truecaller/TruecallerPipelinesPage";
import TruecallerPhoneNumbersPage from "../pages/truecaller/TruecallerPhoneNumbersPage";
import TruecallerLogsPage from "../pages/truecaller/TruecallerLogsPage";
import TruecallerStatisticsPage from "../pages/truecaller/TruecallerStatisticsPage";

/* WeChat */
import WechatOverviewPage from "../pages/WeChat/WechatOverviewPage";
import WechatPipelinesPage from "../pages/WeChat/WechatPipelinesPage";
import WechatKeywordsPage from "../pages/WeChat/WechatKeywordsPage";
import WechatLogsPage from "../pages/WeChat/WechatLogsPage";
import WechatStatisticsPage from "../pages/WeChat/WechatStatisticsPage";

import SettingsPage from "../pages/Settings/SettingsPage";
import SettingsAccountPage from "../pages/Settings/SettingsAccountPage";
import SettingsUsersPage from "../pages/Settings/SettingsUsersPage";
import SettingsAlertsPage from "../pages/Settings/SettingsAlertsPage";

// Set in .env.fortress: embedded in Fortress there is one sign-in for the
// whole platform, so this app never shows its own login form -- a lost or
// expired session sends the whole tab to the platform's login instead.
const PLATFORM_LOGIN_URL = import.meta.env.VITE_PLATFORM_LOGIN_URL as string | undefined;

function PlatformLoginRedirect() {
    useEffect(() => {
        (window.top ?? window).location.href = PLATFORM_LOGIN_URL!;
    }, []);
    return null;
}

export default function AppRouter() {
    return (
        <Routes>
            <Route
                path="/login"
                element={PLATFORM_LOGIN_URL ? <PlatformLoginRedirect /> : <LoginPage />}
            />

            <Route element={<RequireAuth />}>
                <Route element={<AppLayout />}>
                    <Route
                        index
                        element={<Navigate to="/social-analytics" replace />}
                    />

                    <Route
                        path="/post-viewer"
                        element={<PostViewerPage />}
                    />

                    <Route
                        path="/social-analytics"
                        element={<SocialAnalyticsPage />}
                    />

                    <Route path="/help" element={<HelpPage />} />

                    <Route
                        path="/dashboard"
                        element={<DashboardPage />}
                    />

                    {/* YouTube */}
                    <Route path="/youtube">
                        <Route index element={<OverviewPage />} />
                        <Route path="pipelines" element={<PipelinesPage />} />
                        <Route path="keywords" element={<KeywordsPage />} />
                        <Route path="channels" element={<ChannelsPage />} />
                        <Route path="logs" element={<LogsPage />} />
                        <Route path="statistics" element={<StatisticsPage />} />
                    </Route>

                    {/* LinkedIn */}
                    <Route path="/linkedin">
                        <Route index element={<LinkedInOverviewPage />} />
                        <Route path="pipelines" element={<LinkedInPipelinesPage />} />
                        <Route path="keywords" element={<LinkedInKeywordsPage />} />
                        <Route path="sources" element={<LinkedInSourcesPage />} />
                        <Route path="logs" element={<LinkedInLogsPage />} />
                        <Route path="statistics" element={<LinkedInStatisticsPage />} />
                    </Route>

                    {/* Snapchat */}
                    <Route path="/snapchat">
                        <Route index element={<SnapchatOverviewPage />} />
                        <Route path="pipelines" element={<SnapchatPipelinesPage />} />
                        <Route path="keywords" element={<SnapchatKeywordsPage />} />
                        <Route path="logs" element={<SnapchatLogsPage />} />
                        <Route path="statistics" element={<SnapchatStatisticsPage />} />
                    </Route>

                    {/* Telegram */}
                    <Route path="/telegram">
                        <Route index element={<TelegramOverviewPage />} />
                        <Route path="pipelines" element={<TelegramPipelinesPage />} />
                        <Route path="channels" element={<TelegramChannelsPage />} />
                        <Route path="logs" element={<TelegramLogsPage />} />
                        <Route path="statistics" element={<TelegramStatisticsPage />} />
                    </Route>

                    {/* Instagram */}
                    <Route path="/instagram">
                        <Route index element={<InstagramOverviewPage />} />
                        <Route path="pipelines" element={<InstagramPipelinesPage />} />
                        <Route path="hashtags" element={<InstagramHashtagsPage />} />
                        <Route path="profiles" element={<InstagramProfilesPage />} />
                        <Route path="logs" element={<InstagramLogsPage />} />
                        <Route path="statistics" element={<InstagramStatisticsPage />} />
                    </Route>

                    {/* Facebook */}
                    <Route path="/facebook">
                        <Route index element={<FacebookOverviewPage />} />
                        <Route path="pipelines" element={<FacebookPipelinesPage />} />
                        <Route path="keywords" element={<FacebookKeywordsPage />} />
                        <Route path="profiles" element={<FacebookProfilesPage />} />
                        <Route path="logs" element={<FacebookLogsPage />} />
                        <Route path="statistics" element={<FacebookStatisticsPage />} />
                    </Route>

                    {/* WhatsApp */}
                    <Route path="/whatsapp">
                        <Route index element={<WhatsAppOverviewPage />} />
                        <Route path="pipelines" element={<WhatsAppPipelinesPage />} />
                        <Route path="channels" element={<WhatsAppChannelsPage />} />
                        <Route path="logs" element={<WhatsAppLogsPage />} />
                        <Route path="statistics" element={<WhatsAppStatisticsPage />} />
                    </Route>

                    {/* Reddit */}
                    <Route path="/reddit">
                        <Route index element={<RedditOverviewPage />} />
                        <Route path="pipelines" element={<RedditPipelinesPage />} />
                        <Route path="hashtags" element={<RedditHashtagsPage />} />
                        <Route path="keywords" element={<RedditKeywordsPage />} />
                        <Route path="logs" element={<RedditLogsPage />} />
                        <Route path="statistics" element={<RedditStatisticsPage />} />
                    </Route>

                    {/* Pinterest */}
                    <Route path="/pinterest">
                        <Route index element={<PinterestOverviewPage />} />
                        <Route path="pipelines" element={<PinterestPipelinesPage />} />
                        <Route path="keywords" element={<PinterestKeywordsPage />} />
                        <Route path="logs" element={<PinterestLogsPage />} />
                        <Route path="statistics" element={<PinterestStatisticsPage />} />
                    </Route>

                    {/* Twitter */}
                    <Route path="/twitter">
                        <Route index element={<TwitterOverviewPage />} />
                        <Route path="pipelines" element={<TwitterPipelinesPage />} />
                        <Route path="profiles" element={<TwitterProfilesPage />} />
                        <Route path="logs" element={<TwitterLogsPage />} />
                        <Route path="statistics" element={<TwitterStatisticsPage />} />
                    </Route>

                    {/* Mastodon */}
                    <Route path="/mastodon">
                        <Route index element={<MastodonOverviewPage />} />
                        <Route path="pipelines" element={<MastodonPipelinesPage />} />
                        <Route path="hashtags" element={<MastodonHashtagsPage />} />
                        <Route path="logs" element={<MastodonLogsPage />} />
                        <Route path="statistics" element={<MastodonStatisticsPage />} />
                    </Route>

                    {/* TikTok */}
                    <Route path="/tiktok">
                        <Route index element={<TikTokOverviewPage />} />
                        <Route path="pipelines" element={<TikTokPipelinesPage />} />
                        <Route path="keywords" element={<TikTokKeywordsPage />} />
                        <Route path="logs" element={<TikTokLogsPage />} />
                        <Route path="statistics" element={<TikTokStatisticsPage />} />
                    </Route>

                    {/* Baidu Tieba */}
                    <Route path="/baidu-tieba">
                        <Route index element={<BaiduTiebaOverviewPage />} />
                        <Route path="pipelines" element={<BaiduTiebaPipelinesPage />} />
                        <Route path="keywords" element={<BaiduTiebaKeywordsPage />} />
                        <Route path="logs" element={<BaiduTiebaLogsPage />} />
                        <Route path="statistics" element={<BaiduTiebaStatisticsPage />} />
                    </Route>

                    {/* Baidu Video */}
                    <Route path="/baidu-video">
                        <Route index element={<BaiduVideoOverviewPage />} />
                        <Route path="pipelines" element={<BaiduVideoPipelinesPage />} />
                        <Route path="keywords" element={<BaiduVideoKeywordsPage />} />
                        <Route path="logs" element={<BaiduVideoLogsPage />} />
                        <Route path="statistics" element={<BaiduVideoStatisticsPage />} />
                    </Route>

                    {/* Baidu Image */}
                    <Route path="/baidu-image">
                        <Route index element={<BaiduImageOverviewPage />} />
                        <Route path="pipelines" element={<BaiduImagePipelinesPage />} />
                        <Route path="keywords" element={<BaiduImageKeywordsPage />} />
                        <Route path="logs" element={<BaiduImageLogsPage />} />
                        <Route path="statistics" element={<BaiduImageStatisticsPage />} />
                    </Route>

                    {/* Truth Social */}
                    <Route path="/truthsocial">
                        <Route index element={<TruthSocialOverviewPage />} />
                        <Route path="pipelines" element={<TruthSocialPipelinesPage />} />
                        <Route path="keywords" element={<TruthSocialKeywordsPage />} />
                        <Route path="logs" element={<TruthSocialLogsPage />} />
                        <Route path="statistics" element={<TruthSocialStatisticsPage />} />
                    </Route>

                    {/* Weibo */}
                    <Route path="/weibo">
                        <Route index element={<WeiboOverviewPage />} />
                        <Route path="pipelines" element={<WeiboPipelinesPage />} />
                        <Route path="keywords" element={<WeiboKeywordsPage />} />
                        <Route path="logs" element={<WeiboLogsPage />} />
                        <Route path="statistics" element={<WeiboStatisticsPage />} />
                    </Route>

                    {/* ChirpWire */}
                    <Route path="/chirpwire">
                        <Route index element={<ChirpwireOverviewPage />} />
                        <Route path="pipelines" element={<ChirpwirePipelinesPage />} />
                        <Route path="hashtags" element={<ChirpwireHashtagsPage />} />
                        <Route path="logs" element={<ChirpwireLogsPage />} />
                        <Route path="statistics" element={<ChirpwireStatisticsPage />} />
                    </Route>

                    {/* Discord */}
                    <Route path="/discord">
                        <Route index element={<DiscordOverviewPage />} />
                        <Route path="pipelines" element={<DiscordPipelinesPage />} />
                        <Route path="keywords" element={<DiscordKeywordsPage />} />
                        <Route path="logs" element={<DiscordLogsPage />} />
                        <Route path="statistics" element={<DiscordStatisticsPage />} />
                    </Route>

                    {/* Element */}
                    <Route path="/element">
                        <Route index element={<ElementOverviewPage />} />
                        <Route path="pipelines" element={<ElementPipelinesPage />} />
                        <Route path="rooms" element={<ElementRoomsPage />} />
                        <Route path="logs" element={<ElementLogsPage />} />
                        <Route path="statistics" element={<ElementStatisticsPage />} />
                    </Route>

                    {/* Rocket.Chat */}
                    <Route path="/rocket-chat">
                        <Route index element={<RocketChatOverviewPage />} />
                        <Route path="pipelines" element={<RocketChatPipelinesPage />} />
                        <Route path="channels" element={<RocketChatChannelsPage />} />
                        <Route path="logs" element={<RocketChatLogsPage />} />
                        <Route path="statistics" element={<RocketChatStatisticsPage />} />
                    </Route>

                    {/* Truecaller */}
                    <Route path="/truecaller">
                        <Route index element={<TruecallerOverviewPage />} />
                        <Route path="pipelines" element={<TruecallerPipelinesPage />} />
                        <Route path="phone-numbers" element={<TruecallerPhoneNumbersPage />} />
                        <Route path="logs" element={<TruecallerLogsPage />} />
                        <Route path="statistics" element={<TruecallerStatisticsPage />} />
                    </Route>

                    {/* WeChat */}
                    <Route path="/wechat">
                        <Route index element={<WechatOverviewPage />} />
                        <Route path="pipelines" element={<WechatPipelinesPage />} />
                        <Route path="keywords" element={<WechatKeywordsPage />} />
                        <Route path="logs" element={<WechatLogsPage />} />
                        <Route path="statistics" element={<WechatStatisticsPage />} />
                    </Route>

                    {/* Settings */}
                    <Route path="/settings" element={<SettingsPage />}>
                        <Route index element={<SettingsAccountPage />} />

                        <Route element={<RequireAdmin />}>
                            <Route path="users" element={<SettingsUsersPage />} />
                            <Route path="alerts" element={<SettingsAlertsPage />} />
                        </Route>
                    </Route>

                    <Route path="*" element={<Navigate to="/social-analytics" replace />} />
                </Route>
            </Route>
            <Route path="*" element={<Navigate to="/social-analytics" replace />} />
        </Routes>
    );
}