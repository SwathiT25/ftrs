import { useState } from "react";
import {
    Box,
    Grid,
    Typography,
    Button,
    CircularProgress,
} from "@mui/material";

import {
    PublicRounded as PublicRoundedIcon,
    HubRounded as HubRoundedIcon,
    CheckCircleRounded as CheckCircleRoundedIcon,
    WarningAmberRounded as WarningAmberRoundedIcon,
    PlayCircleRounded as PlayCircleRoundedIcon,
    TranslateRounded as TranslateRoundedIcon,
    DashboardRounded as DashboardRoundedIcon,
} from "@mui/icons-material";

import SystemStatusCard from "../../components/dashboard/SystemStatusCard";
import MetricCard from "../../components/dashboard/MetricCard";
import TranslationStatsCard from "../../components/dashboard/TranslationStatsCard";
import ProcessPipelineMetricsCard from "../../components/dashboard/ProcessPipelineMetricsCard";

import { useQuery } from "@tanstack/react-query";

import {
    getYoutubePipelineSummary,
    getLinkedinPipelineSummary,
    getSnapchatPipelineSummary,
    getInstagramPipelineSummary,
    getFacebookPipelineSummary,
    getRedditPipelineSummary,
    getPinterestPipelineSummary,
    getTelegramPipelineSummary,
    getWhatsappPipelineSummary,
    getTwitterPipelineSummary,
    getMastodonPipelineSummary,
    getTiktokPipelineSummary,
    getTruthSocialPipelineSummary,
    getDiscordPipelineSummary,
    getElementPipelineSummary,
    getRocketChatPipelineSummary,
    getTruecallerPipelineSummary,
    getWechatPipelineSummary,
    getWeiboPipelineSummary,
    getChirpwirePipelineSummary,
    getBaiduImagePipelineSummary,
    getBaiduTiebaPipelineSummary,
    getBaiduVideoPipelineSummary,
    getProcessPipelineSummary,
} from "../../services/system";

type View = "platform" | "translation";

export default function DashboardPage() {

    const [activeView, setActiveView] = useState<View>("platform");

    const { data: youtube, isLoading: youtubeLoading, error: youtubeError } = useQuery({
        queryKey: ["youtube-dashboard"],
        queryFn: getYoutubePipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: linkedin, isLoading: linkedinLoading, error: linkedinError } = useQuery({
        queryKey: ["linkedin-dashboard"],
        queryFn: getLinkedinPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: snapchat, isLoading: snapchatLoading, error: snapchatError } = useQuery({
        queryKey: ["snapchat-dashboard"],
        queryFn: getSnapchatPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: instagram, isLoading: instagramLoading, error: instagramError } = useQuery({
        queryKey: ["instagram-dashboard"],
        queryFn: getInstagramPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: facebook, isLoading: facebookLoading, error: facebookError } = useQuery({
        queryKey: ["facebook-dashboard"],
        queryFn: getFacebookPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: reddit, isLoading: redditLoading, error: redditError } = useQuery({
        queryKey: ["reddit-dashboard"],
        queryFn: getRedditPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: pinterest, isLoading: pinterestLoading, error: pinterestError } = useQuery({
        queryKey: ["pinterest-dashboard"],
        queryFn: getPinterestPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: telegram, isLoading: telegramLoading, error: telegramError } = useQuery({
        queryKey: ["telegram-dashboard"],
        queryFn: getTelegramPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: whatsapp, isLoading: whatsappLoading, error: whatsappError } = useQuery({
        queryKey: ["whatsapp-dashboard"],
        queryFn: getWhatsappPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: twitter, isLoading: twitterLoading, error: twitterError } = useQuery({
        queryKey: ["twitter-dashboard"],
        queryFn: getTwitterPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: mastodon, isLoading: mastodonLoading, error: mastodonError } = useQuery({
        queryKey: ["mastodon-dashboard"],
        queryFn: getMastodonPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: tiktok, isLoading: tiktokLoading, error: tiktokError } = useQuery({
        queryKey: ["tiktok-dashboard"],
        queryFn: getTiktokPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: truthsocial, isLoading: truthsocialLoading, error: truthsocialError } = useQuery({
        queryKey: ["truthsocial-dashboard"],
        queryFn: getTruthSocialPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: discord, isLoading: discordLoading, error: discordError } = useQuery({
        queryKey: ["discord-dashboard"],
        queryFn: getDiscordPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: element, isLoading: elementLoading, error: elementError } = useQuery({
        queryKey: ["element-dashboard"],
        queryFn: getElementPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: rocketchat, isLoading: rocketchatLoading, error: rocketchatError } = useQuery({
        queryKey: ["rocketchat-dashboard"],
        queryFn: getRocketChatPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: truecaller, isLoading: truecallerLoading, error: truecallerError } = useQuery({
        queryKey: ["truecaller-dashboard"],
        queryFn: getTruecallerPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: wechat, isLoading: wechatLoading, error: wechatError } = useQuery({
        queryKey: ["wechat-dashboard"],
        queryFn: getWechatPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: weibo, isLoading: weiboLoading, error: weiboError } = useQuery({
        queryKey: ["weibo-dashboard"],
        queryFn: getWeiboPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: chirpwire, isLoading: chirpwireLoading, error: chirpwireError } = useQuery({
        queryKey: ["chirpwire-dashboard"],
        queryFn: getChirpwirePipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: baiduImage, isLoading: baiduImageLoading, error: baiduImageError } = useQuery({
        queryKey: ["baidu-image-dashboard"],
        queryFn: getBaiduImagePipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: baiduTieba, isLoading: baiduTiebaLoading, error: baiduTiebaError } = useQuery({
        queryKey: ["baidu-tieba-dashboard"],
        queryFn: getBaiduTiebaPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: baiduVideo, isLoading: baiduVideoLoading, error: baiduVideoError } = useQuery({
        queryKey: ["baidu-video-dashboard"],
        queryFn: getBaiduVideoPipelineSummary,
        retry: 1,
        refetchInterval: 45_000,
    });

    const { data: processPipeline, isLoading: processPipelineLoading } = useQuery({
        queryKey: ["process-pipeline-summary"],
        queryFn: getProcessPipelineSummary,
        retry: 1,
        refetchInterval: 30_000,
    });

    const linkedinPipelines = linkedin?.pipelines ?? [];
    const snapchatPipelines = snapchat?.pipelines ?? [];
    const instagramPipelines = instagram?.pipelines ?? [];
    const facebookPipelines = facebook?.pipelines ?? [];
    const redditPipelines = reddit?.pipelines ?? [];
    const pinterestPipelines = pinterest?.pipelines ?? [];
    const telegramPipelines = telegram?.pipelines ?? [];
    const whatsappPipelines = whatsapp?.pipelines ?? [];
    const twitterPipelines = twitter?.pipelines ?? [];
    const mastodonPipelines = mastodon?.pipelines ?? [];
    const tiktokPipelines = tiktok?.pipelines ?? [];
    const truthsocialPipelines = truthsocial?.pipelines ?? [];
    const discordPipelines = discord?.pipelines ?? [];
    const elementPipelines = element?.pipelines ?? [];
    const rocketchatPipelines = rocketchat?.pipelines ?? [];
    const truecallerPipelines = truecaller?.pipelines ?? [];
    const wechatPipelines = wechat?.pipelines ?? [];
    const weiboPipelines = weibo?.pipelines ?? [];
    const chirpwirePipelines = chirpwire?.pipelines ?? [];
    const baiduImagePipelines = baiduImage?.pipelines ?? [];
    const baiduTiebaPipelines = baiduTieba?.pipelines ?? [];
    const baiduVideoPipelines = baiduVideo?.pipelines ?? [];

    const totalPipelines =
        (youtube?.length ?? 0) +
        linkedinPipelines.length +
        snapchatPipelines.length +
        instagramPipelines.length +
        facebookPipelines.length +
        redditPipelines.length +
        pinterestPipelines.length +
        telegramPipelines.length +
        whatsappPipelines.length +
        twitterPipelines.length +
        mastodonPipelines.length +
        tiktokPipelines.length +
        truthsocialPipelines.length +
        baiduImagePipelines.length +
        baiduTiebaPipelines.length +
        discordPipelines.length +
        weiboPipelines.length +
        chirpwirePipelines.length +
        baiduVideoPipelines.length +
        elementPipelines.length +
        rocketchatPipelines.length +
        truecallerPipelines.length +
        wechatPipelines.length;

    const successful =
        (youtube?.filter(p => p.status === "SUCCESS").length ?? 0) +
        linkedinPipelines.filter(p => p.status === "SUCCESS").length +
        snapchatPipelines.filter(p => p.status === "SUCCESS").length +
        instagramPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        facebookPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        redditPipelines.filter(p => p.status === "SUCCESS").length +
        pinterestPipelines.filter(p => p.status === "SUCCESS").length +
        telegramPipelines.filter((p: { status: string }) => p.status === "SUCCESS").length +
        whatsappPipelines.filter(p => p.status === "SUCCESS").length +
        twitterPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        mastodonPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        tiktokPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        truthsocialPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        baiduImagePipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        baiduTiebaPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        discordPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        weiboPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        chirpwirePipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        baiduVideoPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        elementPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        rocketchatPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        truecallerPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length +
        wechatPipelines.filter(p => p.status.toUpperCase() === "SUCCESS").length;

    const partialSuccess =
        (youtube?.filter(p => p.status === "PARTIAL_SUCCESS").length ?? 0) +
        linkedinPipelines.filter(p => p.status === "PARTIAL_SUCCESS").length +
        snapchatPipelines.filter(p => p.status === "PARTIAL_SUCCESS").length +
        instagramPipelines.filter(p => p.status.toUpperCase() === "PARTIAL_SUCCESS").length +
        facebookPipelines.filter(p => p.status.toUpperCase() === "PARTIAL_SUCCESS").length +
        redditPipelines.filter(p => p.status === "PARTIAL_SUCCESS").length +
        pinterestPipelines.filter(p => p.status === "PARTIAL_SUCCESS").length +
        telegramPipelines.filter((p: { status: string }) => p.status === "PARTIAL_SUCCESS").length +
        whatsappPipelines.filter(p => p.status === "PARTIAL_SUCCESS").length +
        twitterPipelines.filter(p => p.status.toUpperCase() === "PARTIAL_SUCCESS").length +
        mastodonPipelines.filter(p => p.status.toUpperCase() === "PARTIAL_SUCCESS").length +
        tiktokPipelines.filter(p => p.status.toUpperCase() === "PARTIAL_SUCCESS").length +
        truthsocialPipelines.filter(p => p.status.toUpperCase() === "PARTIAL_SUCCESS").length +
        baiduImagePipelines.filter(p => p.status.toUpperCase() === "PARTIAL_SUCCESS").length +
        baiduTiebaPipelines.filter(p => p.status.toUpperCase() === "PARTIAL_SUCCESS").length +
        discordPipelines.filter(p => p.status.toUpperCase() === "PARTIAL_SUCCESS").length +
        // weibo_pipeline_runs' status is "partial", not "partial_success" -- accept both
        weiboPipelines.filter(p => {
            const status = p.status.toUpperCase();
            return status === "PARTIAL_SUCCESS" || status === "PARTIAL";
        }).length +
        chirpwirePipelines.filter(p => p.status.toUpperCase() === "PARTIAL_SUCCESS").length +
        baiduVideoPipelines.filter(p => p.status.toUpperCase() === "PARTIAL_SUCCESS").length +
        elementPipelines.filter(p => {
            const status = p.status.toUpperCase();
            return status === "PARTIAL_SUCCESS" || status === "PARTIAL";
        }).length +
        rocketchatPipelines.filter(p => {
            const status = p.status.toUpperCase();
            return status === "PARTIAL_SUCCESS" || status === "PARTIAL";
        }).length +
        truecallerPipelines.filter(p => {
            const status = p.status.toUpperCase();
            return status === "PARTIAL_SUCCESS" || status === "PARTIAL";
        }).length +
        wechatPipelines.filter(p => {
            const status = p.status.toUpperCase();
            return status === "PARTIAL_SUCCESS" || status === "PARTIAL";
        }).length;

    const running =
        (youtube?.filter(p => p.status === "RUNNING").length ?? 0) +
        linkedinPipelines.filter(p => p.status === "RUNNING").length +
        snapchatPipelines.filter(p => p.status === "RUNNING").length +
        instagramPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        facebookPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        redditPipelines.filter(p => p.status === "RUNNING").length +
        pinterestPipelines.filter(p => p.status === "RUNNING").length +
        telegramPipelines.filter((p: { status: string }) => p.status === "RUNNING").length +
        whatsappPipelines.filter(p => p.status === "RUNNING").length +
        twitterPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        mastodonPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        tiktokPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        truthsocialPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        baiduImagePipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        baiduTiebaPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        discordPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        weiboPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        chirpwirePipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        baiduVideoPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        elementPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        rocketchatPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        truecallerPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length +
        wechatPipelines.filter(p => p.status.toUpperCase() === "RUNNING").length;

    const allLoading =
        youtubeLoading && linkedinLoading && snapchatLoading && instagramLoading &&
        facebookLoading && redditLoading && pinterestLoading && telegramLoading && whatsappLoading &&
        twitterLoading && mastodonLoading && tiktokLoading && truthsocialLoading && baiduImageLoading &&
        baiduTiebaLoading && baiduVideoLoading &&
        weiboLoading && chirpwireLoading && discordLoading && elementLoading && rocketchatLoading && truecallerLoading && wechatLoading;

    if (allLoading) {
        return (
            <Box sx={{ display: "flex", flexDirection: "column", justifyContent: "center", alignItems: "center", minHeight: "50vh", gap: 2 }}>
                <CircularProgress size={44} sx={{ color: "primary.main" }} />
                <Typography sx={{ color: "text.secondary", fontSize: "0.95rem" }}>
                    Loading data streams and platform status...
                </Typography>
            </Box>
        );
    }

    // A platform failing to load (e.g. a DB that isn't reachable) shouldn't
    // block the whole dashboard — the platforms that did load still render,
    // and failed ones just contribute 0 to the aggregate metrics above via
    // the `?? []` / `?? 0` fallbacks.
    const platformStatuses: { name: string; error: unknown }[] = [
        { name: "YouTube", error: youtubeError },
        { name: "LinkedIn", error: linkedinError },
        { name: "Snapchat", error: snapchatError },
        { name: "Instagram", error: instagramError },
        { name: "Facebook", error: facebookError },
        { name: "Reddit", error: redditError },
        { name: "Pinterest", error: pinterestError },
        { name: "Telegram", error: telegramError },
        { name: "WhatsApp", error: whatsappError },
        { name: "Twitter", error: twitterError },
        { name: "Mastodon", error: mastodonError },
        { name: "TikTok", error: tiktokError },
        { name: "Truth Social", error: truthsocialError },
        { name: "Baidu Image", error: baiduImageError },
        { name: "Baidu Tieba", error: baiduTiebaError },
        { name: "Baidu Video", error: baiduVideoError },
        { name: "Discord", error: discordError },
        { name: "Weibo", error: weiboError },
        { name: "ChirpWire", error: chirpwireError },
        { name: "Element", error: elementError },
        { name: "Rocket.Chat", error: rocketchatError },
        { name: "Truecaller", error: truecallerError },
        { name: "WeChat", error: wechatError },
    ];

    // The Platforms metric is derived from this list, so adding a platform
    // here (or removing one) keeps the count correct without a manual edit.
    const totalPlatforms = platformStatuses.length;

    const failedPlatforms = platformStatuses
        .filter(p => p.error)
        .map(p => p.name);

    const isPlatformView = activeView === "platform";
    const isTranslationView = activeView === "translation";

    return (
        <>
            <Box sx={{ mb: 5 }}>

                {/* ── Page heading + view-switcher buttons ───────────────── */}
                <Box sx={{
                    display: "flex",
                    alignItems: "flex-start",
                    justifyContent: "space-between",
                    flexWrap: "wrap",
                    gap: 2,
                    mb: 4,
                }}>
                    <Box>
                        <Typography variant="h3" sx={{ fontWeight: 800, mb: 1 }}>
                            Dashboard
                        </Typography>
                        <Typography color="text.secondary">
                            {isPlatformView
                                ? "Operational overview across every monitoring platform."
                                : "Overview of translation statistics across all monitored platforms."}
                        </Typography>
                    </Box>

                    {/* Toggle buttons */}
                    <Box sx={{ display: "flex", flexWrap: "wrap", gap: 1.5, mt: 0.5 }}>
                        <Button
                            id="platform-overview-btn"
                            variant={isPlatformView ? "contained" : "outlined"}
                            startIcon={<DashboardRoundedIcon />}
                            onClick={() => setActiveView("platform")}
                            sx={{
                                borderRadius: 1,
                                textTransform: "none",
                                fontWeight: 700,
                                fontSize: 14,
                                ...(isPlatformView
                                    ? {
                                        bgcolor: "#334155",
                                        "&:hover": { bgcolor: "#1e293b" },
                                        boxShadow: "0 2px 8px rgba(51,65,85,0.35)",
                                    }
                                    : {
                                        borderColor: "#334155",
                                        color: "text.secondary",
                                        "&:hover": { borderColor: "#475569", bgcolor: "transparent" },
                                    }),
                            }}
                        >
                            Platform Overview
                        </Button>

                        <Button
                            id="translation-stats-btn"
                            variant={isTranslationView ? "contained" : "outlined"}
                            startIcon={<TranslateRoundedIcon />}
                            onClick={() => setActiveView("translation")}
                            sx={{
                                borderRadius: 1,
                                textTransform: "none",
                                fontWeight: 700,
                                fontSize: 14,
                                ...(isTranslationView
                                    ? {
                                        bgcolor: "#6366f1",
                                        "&:hover": { bgcolor: "#4f46e5" },
                                        boxShadow: "0 2px 8px rgba(99,102,241,0.35)",
                                    }
                                    : {
                                        borderColor: "#6366f1",
                                        color: "#6366f1",
                                        "&:hover": { borderColor: "#4f46e5", bgcolor: "transparent" },
                                    }),
                            }}
                        >
                            Translation Statistics
                        </Button>
                    </Box>
                </Box>

                {failedPlatforms.length > 0 && (
                    <Typography color="warning.main" sx={{ mt: 1 }}>
                        Couldn't load data for: {failedPlatforms.join(", ")}.
                    </Typography>
                )}

                {/* ── Platform Overview view ──────────────────────────────── */}
                {isPlatformView && (
                    <Grid container spacing={{ xs: 2, lg: 3 }} sx={{ mt: { xs: 3, md: 4 }, mb: { xs: 3, md: 5 } }}>

                        <Grid size={{ xs: 12, sm: 6, md: 4, lg: 2.4 }}>
                            <MetricCard
                                title="Platforms"
                                subtitle="Active platforms"
                                value={totalPlatforms}
                                color="#2563eb"
                                icon={<PublicRoundedIcon />}
                            />
                        </Grid>

                        <Grid size={{ xs: 12, sm: 6, md: 4, lg: 2.4 }}>
                            <MetricCard
                                title="Pipelines"
                                subtitle="Monitoring services"
                                value={totalPipelines}
                                color="#7c3aed"
                                icon={<HubRoundedIcon />}
                            />
                        </Grid>

                        <Grid size={{ xs: 12, sm: 6, md: 4, lg: 2.4 }}>
                            <MetricCard
                                title="Successful"
                                subtitle="Healthy pipelines"
                                value={successful}
                                color="#16a34a"
                                icon={<CheckCircleRoundedIcon />}
                            />
                        </Grid>

                        <Grid size={{ xs: 12, sm: 6, md: 6, lg: 2.4 }}>
                            <MetricCard
                                title="Partial"
                                subtitle="Completed with warnings"
                                value={partialSuccess}
                                color="#d97706"
                                icon={<WarningAmberRoundedIcon />}
                            />
                        </Grid>

                        <Grid size={{ xs: 12, sm: 6, md: 6, lg: 2.4 }}>
                            <MetricCard
                                title="Running"
                                subtitle="Currently executing"
                                value={running}
                                color="#ea580c"
                                icon={<PlayCircleRoundedIcon />}
                            />
                        </Grid>

                        <Grid size={{ xs: 12 }}>
                            <ProcessPipelineMetricsCard
                                data={processPipeline ?? null}
                                isLoading={processPipelineLoading}
                            />
                        </Grid>

                        <Grid size={{ xs: 12 }}>
                            <SystemStatusCard
                                youtube={youtube ?? []}
                                linkedin={linkedinPipelines}
                                snapchat={snapchatPipelines}
                                instagram={instagramPipelines}
                                facebook={facebookPipelines}
                                reddit={redditPipelines}
                                pinterest={pinterestPipelines}
                                telegram={telegramPipelines}
                                whatsapp={whatsappPipelines}
                                twitter={twitterPipelines}
                                mastodon={mastodonPipelines}
                                tiktok={tiktokPipelines}
                                truthsocial={truthsocialPipelines}
                                discord={discordPipelines}
                                element={elementPipelines}
                                rocketchat={rocketchatPipelines}
                                truecaller={truecallerPipelines}
                                wechat={wechatPipelines}
                                weibo={weiboPipelines}
                                chirpwire={chirpwirePipelines}
                                baiduImage={baiduImagePipelines}
                                baiduTieba={baiduTiebaPipelines}
                                baiduVideo={baiduVideoPipelines}
                            />
                        </Grid>

                    </Grid>
                )}

                {/* ── Translation Statistics view ─────────────────────────── */}
                {isTranslationView && (
                    <Box sx={{ mt: 2 }}>
                        <TranslationStatsCard />
                    </Box>
                )}

            </Box>
        </>
    );
}