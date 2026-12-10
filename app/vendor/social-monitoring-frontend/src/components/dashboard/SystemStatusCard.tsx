import {
    Card,
    CardContent,
    Chip,
    Divider,
    Stack,
    Typography,
} from "@mui/material";
import { Link as RouterLink } from "react-router-dom";

// Each platform chip opens that platform's overview page.
const PLATFORM_LINKS: { label: string; path: string }[] = [
    { label: "YouTube", path: "/youtube" },
    { label: "LinkedIn", path: "/linkedin" },
    { label: "Snapchat", path: "/snapchat" },
    { label: "Instagram", path: "/instagram" },
    { label: "Facebook", path: "/facebook" },
    { label: "Reddit", path: "/reddit" },
    { label: "Pinterest", path: "/pinterest" },
    { label: "Telegram", path: "/telegram" },
    { label: "WhatsApp", path: "/whatsapp" },
    { label: "Twitter (X)", path: "/twitter" },
    { label: "Mastodon", path: "/mastodon" },
    { label: "TikTok", path: "/tiktok" },
    { label: "Truth Social", path: "/truthsocial" },
    { label: "Baidu Image", path: "/baidu-image" },
    { label: "Baidu Video", path: "/baidu-video" },
    { label: "Baidu Tieba", path: "/baidu-tieba" },
    { label: "Discord", path: "/discord" },
    { label: "Weibo", path: "/weibo" },
    { label: "ChirpWire", path: "/chirpwire" },
    { label: "Element", path: "/element" },
    { label: "Rocket.Chat", path: "/rocket-chat" },
    { label: "Truecaller", path: "/truecaller" },
    { label: "WeChat", path: "/wechat" },
];

type PipelineStatus = {
    pipeline_name: string;
    status: string;
};

type Props = {
    youtube: PipelineStatus[];
    linkedin: PipelineStatus[];
    snapchat: PipelineStatus[];
    instagram: PipelineStatus[];
    facebook: PipelineStatus[];
    reddit: PipelineStatus[];
    pinterest: PipelineStatus[];
    telegram: PipelineStatus[];
    whatsapp: PipelineStatus[];
    twitter: PipelineStatus[];
    mastodon: PipelineStatus[];
    tiktok: PipelineStatus[];
    truthsocial: PipelineStatus[];
    discord?: PipelineStatus[];
    weibo: PipelineStatus[];
    chirpwire: PipelineStatus[];
    baiduImage?: PipelineStatus[];
    baiduTieba?: PipelineStatus[];
    baiduVideo?: PipelineStatus[];
    element?: PipelineStatus[];
    rocketchat?: PipelineStatus[];
    truecaller?: PipelineStatus[];
    wechat?: PipelineStatus[];
};

const pipelineNames: Record<string, string> = {

    channel_monitor: "YouTube Channel Monitor",

    keyword_monitor: "YouTube Keyword Monitor",

    video_metadata_enricher: "Video Metadata Enricher",

    linkedin_keyword_monitor: "LinkedIn Keyword Monitor",

    linkedin_source_monitor: "LinkedIn Source Monitor",

    snapchat_keyword_monitor: "Snapchat Keyword Monitor",

    instagram_hashtag_scraper: "Instagram Hashtag Scraper",

    instagram_profile_scraper: "Instagram Profile Scraper",

    facebook_keyword_scraper: "Facebook Keyword Scraper",

    facebook_profile_scraper: "Facebook Profile Scraper",

    reddit_keyword_scraper: "Reddit Keyword Scraper",

    pinterest_keyword_scraper: "Pinterest Keyword Scraper",

    telegram_pipeline: "Telegram Channel Monitor",

    whatsapp_channel_monitor: "WhatsApp Channel Monitor",

    twitter: "Twitter Collector",

    mastodon_hashtag_collector: "Mastodon Hashtag Collector",

    tiktok_keyword_scraper: "TikTok Keyword Scraper",

    truth_social: "Truth Social Scraper",
    discord_keyword_scraper: "Discord Keyword Scraper",
    "Element Room Scraper": "Element Room Scraper",
    element_room_scraper: "Element Room Scraper",
    rocketchat_channel_scraper: "Rocket.Chat Channel Scraper",
    weibo: "Weibo Scraper",
    chirpwire: "ChirpWire Collector",
    baidu_image_acjson_scraper: "Baidu Image Scraper",
    baidu_tieba_scraper: "Baidu Tieba Scraper",
    baidu_video_scraper: "Baidu Video Scraper",
    truecaller_phone_scraper: "Truecaller Phone Scraper",
    truecaller: "Truecaller Phone Scraper",
    wechat_apify_scraper: "WeChat Apify Scraper",

};

const normalizeStatus = (status: string) =>
    status
        .trim()
        .replace(/[\s-]+/g, "_")
        .toUpperCase();


export default function SystemStatusCard({
    youtube,
    linkedin,
    snapchat,
    instagram,
    facebook,
    reddit,
    pinterest,
    telegram,
    whatsapp,
    twitter,
    mastodon,
    tiktok,
    truthsocial,
    discord = [],
    weibo,
    chirpwire,
    baiduImage = [],
    baiduTieba = [],
    baiduVideo = [],
    element = [],
    rocketchat = [],
    truecaller = [],
    wechat = [],
}: Props) {

    const allPipelines = [
        ...youtube,
        ...linkedin,
        ...snapchat,
        ...instagram,
        ...facebook,
        ...reddit,
        ...pinterest,
        ...telegram,
        ...whatsapp,
        ...twitter,
        ...mastodon,
        ...tiktok,
        ...truthsocial,
        ...discord,
        ...weibo,
        ...chirpwire,
        ...baiduImage,
        ...baiduTieba,
        ...baiduVideo,
        ...element,
        ...rocketchat,
        ...truecaller,
        ...wechat,
    ];

    const running = allPipelines.filter(
        p => normalizeStatus(p.status) === "RUNNING"
    );

    // weibo_pipeline_runs' status is "partial", not "partial_success" --
    // weibo is a 3-state platform (success/partial/failure, no "running"
    // row ever written -- see WeiboStatusCard.tsx), so both spellings are
    // accepted here rather than adding a separate weibo-only bucket.
    const partial = allPipelines.filter(p => {
        const status = normalizeStatus(p.status);
        return status === "PARTIAL_SUCCESS" || status === "PARTIAL";
    });

    const successful = allPipelines.filter(
        p => normalizeStatus(p.status) === "SUCCESS"
    );

    const failed = allPipelines.filter(p => {
        const status = normalizeStatus(p.status);

        return (
            status !== "SUCCESS" &&
            status !== "PARTIAL_SUCCESS" &&
            status !== "PARTIAL" &&
            status !== "RUNNING"
        );
    });

    return (

        <Card elevation={0}>

            <CardContent>

                <Typography
                    variant="h6"
                    sx={{ fontWeight: 700 }}
                >
                    System Status
                </Typography>

                <Typography
                    variant="subtitle2"
                    sx={{ mt: 3, fontWeight: 700 }}
                >
                    Platforms
                </Typography>

                <Stack
                    direction="row"
                    spacing={1}
                    useFlexGap
                    sx={{
                        flexWrap: "wrap",
                    }}
                >

                    {PLATFORM_LINKS.map((platform) => (
                        <Chip
                            key={platform.label}
                            size="small"
                            label={platform.label}
                            color="primary"
                            variant="outlined"
                            clickable
                            component={RouterLink}
                            to={platform.path}
                        />
                    ))}
                </Stack>

                <Divider sx={{ my: 3 }} />

                <Typography
                    variant="subtitle2"
                    sx={{
                        fontWeight: 700,
                    }}
                >
                    Running ({running.length})
                </Typography>

                <Stack
                    direction="row"
                    spacing={1}
                    useFlexGap
                    sx={{
                        flexWrap: "wrap",
                    }}
                >

                    {running.map(p => (

                        <Chip

                            key={p.pipeline_name}

                            label={
                                pipelineNames[p.pipeline_name] ??
                                p.pipeline_name
                            }

                            color="warning"

                            size="small"

                        />

                    ))}

                </Stack>

                <Divider sx={{ my: 3 }} />

                <Typography
                    variant="subtitle2"
                    sx={{
                        fontWeight: 700,
                    }}
                >
                    Partial Success ({partial.length})
                </Typography>

                <Stack
                    direction="row"
                    spacing={1}
                    useFlexGap
                    sx={{
                        flexWrap: "wrap",
                    }}
                >

                    {partial.map(p => (

                        <Chip

                            key={p.pipeline_name}

                            label={
                                pipelineNames[p.pipeline_name] ??
                                p.pipeline_name
                            }

                            color="secondary"

                            size="small"

                        />

                    ))}

                </Stack>

                <Divider sx={{ my: 3 }} />

                <Typography
                    variant="subtitle2"
                    sx={{
                        fontWeight: 700,
                    }}
                >
                    Successful ({successful.length})
                </Typography>

                <Stack
                    direction="row"
                    spacing={1}
                    useFlexGap
                    sx={{
                        flexWrap: "wrap",
                    }}
                >

                    {successful.map(p => (

                        <Chip

                            key={p.pipeline_name}

                            label={
                                pipelineNames[p.pipeline_name] ??
                                p.pipeline_name
                            }

                            color="success"

                            size="small"

                        />

                    ))}

                </Stack>

                <Divider sx={{ my: 3 }} />

                <Typography
                    variant="subtitle2"
                    sx={{
                        fontWeight: 700,
                    }}
                >
                    Failed ({failed.length})
                </Typography>

                <Stack
                    direction="row"
                    spacing={1}
                    useFlexGap
                    sx={{
                        flexWrap: "wrap",
                    }}
                >

                    {failed.length === 0 ? (

                        <Chip

                            label="None"

                            color="success"

                            size="small"

                        />

                    ) : (

                        failed.map(p => (

                            <Chip

                                key={p.pipeline_name}

                                label={
                                    pipelineNames[p.pipeline_name] ??
                                    p.pipeline_name
                                }

                                color="error"

                                size="small"

                            />

                        ))

                    )}

                </Stack>

            </CardContent>

        </Card>

    );

}