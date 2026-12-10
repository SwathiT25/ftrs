import { getCentralPipelineRuns } from "./centralPipelineRuns";
import api from "./api";

import type { PipelineSummary } from "../types/pipeline";
import type {
    LinkedinOverviewResponse,
} from "../types/linkedinPipeline";
import type {
    InstagramOverviewResponse,
} from "../types/instagramPipeline";
import type {
    FacebookOverviewResponse,
} from "../types/facebookPipeline";
import type {
    TwitterOverviewResponse,
} from "../types/twitterPipeline";
import type {
    RedditOverviewResponse,
} from "../types/redditPipeline";
import type {
    PinterestOverviewResponse,
} from "../types/pinterestPipeline";
import type {
    MastodonOverviewResponse,
} from "../types/mastodonPipeline";
import type {
    TikTokOverviewResponse,
} from "../types/tiktokPipeline";
import type {
    TruthSocialOverviewResponse,
} from "../types/truthsocialPipeline";
import type { DiscordOverviewResponse } from "../types/discord";
import type {
    WhatsappOverviewResponse,
} from "../types/whatsapp";
import type {
    WeiboOverviewResponse,
    WeiboPipelineRun,
} from "../types/weiboPipeline";
import type {
    ChirpwireOverviewResponse,
    ChirpwirePipelineRun,
} from "../types/chirpwirePipeline";


export async function getYoutubePipelineSummary() {

    const response = await api.get<PipelineSummary[]>(
        "/api/platforms/youtube/overview"
    );

    return response.data;

}

export async function getLinkedinPipelineSummary() {

    const response = await api.get<LinkedinOverviewResponse>(

        "/api/platforms/linkedin/overview"

    );

    return response.data;

}


export async function getPipelineRuns() {
    return getCentralPipelineRuns('youtube', '/api/pipeline-runs');
}

export async function getLinkedinPipelineRuns() {
    return getCentralPipelineRuns('linkedin', '/api/platforms/linkedin/pipeline-runs');
}

export async function getInstagramPipelineSummary() {

    const response = await api.get<InstagramOverviewResponse>(

        "/api/platforms/instagram/overview"

    );

    return response.data;

}

export async function getSnapchatPipelineSummary() {

    const response = await api.get<LinkedinOverviewResponse>(
        "/api/platforms/snapchat/overview"
    );

    return response.data;

}

export async function getInstagramPipelineRuns() {
    return getCentralPipelineRuns('instagram', '/api/platforms/instagram/pipeline-runs');
}

export async function getSnapchatPipelineRuns() {
    return getCentralPipelineRuns('snapchat', '/api/platforms/snapchat/pipeline-runs');
}

export async function getTelegramPipelineSummary() {

    const response = await api.get(
        "/api/platforms/telegram/overview"
    );

    return response.data;  
}         
export async function getFacebookPipelineSummary() {

    const response = await api.get<FacebookOverviewResponse>(

        "/api/platforms/facebook/overview"

    );

    return response.data;

}

export async function getTelegramPipelineRuns() {
    return getCentralPipelineRuns('telegram', '/api/platforms/telegram/pipeline-runs');
}

export async function getFacebookPipelineRuns() {
    return getCentralPipelineRuns('facebook', '/api/platforms/facebook/pipeline-runs');
}

export async function getTwitterPipelineSummary() {

    const response = await api.get<TwitterOverviewResponse>(

        "/api/platforms/twitter/overview"

    );

    return response.data;

}

export async function getTwitterPipelineRuns() {
    return getCentralPipelineRuns('twitter', '/api/platforms/twitter/pipeline-runs');
}

export async function getWhatsappPipelineSummary() {

    const response = await api.get<WhatsappOverviewResponse>(
        "/api/platforms/whatsapp/overview"
    );

    return response.data;
}

export async function getWhatsappPipelineRuns() {
    return getCentralPipelineRuns('whatsapp', '/api/platforms/whatsapp/pipeline-runs');
}

export async function getRedditPipelineSummary() {

    const response = await api.get<RedditOverviewResponse>(
        "/api/platforms/reddit/overview"
    );

    return response.data;
}

export async function getRedditPipelineRuns() {
    return getCentralPipelineRuns('reddit', '/api/platforms/reddit/pipeline-runs');
}

export async function getPinterestPipelineSummary() {

    const response = await api.get<PinterestOverviewResponse>(
        "/api/platforms/pinterest/overview"
    );

    return response.data;
}

export async function getPinterestPipelineRuns() {
    return getCentralPipelineRuns('pinterest', '/api/platforms/pinterest/pipeline-runs');
}

export async function getMastodonPipelineSummary() {

    const response = await api.get<MastodonOverviewResponse>(
        "/api/platforms/mastodon/overview"
    );

    return response.data;
}

export async function getBaiduImagePipelineSummary() {

    const response = await api.get<{ pipelines: { pipeline_name: string; status: string }[] }>(
        "/api/platforms/baidu-image/overview"
    );

    return response.data;
}

export async function getBaiduTiebaPipelineSummary() {

    const response = await api.get<{ pipelines: { pipeline_name: string; status: string }[] }>(
        "/api/platforms/baidu-tieba/overview"
    );

    // The Tieba scraper records "PARTIAL"; the dashboard counts PARTIAL_SUCCESS.
    return {
        ...response.data,
        pipelines: (response.data.pipelines ?? []).map(p => ({
            ...p,
            status: p.status?.toUpperCase() === "PARTIAL" ? "PARTIAL_SUCCESS" : p.status,
        })),
    };
}

export async function getBaiduVideoPipelineSummary() {

    const response = await api.get<{ pipelines: { pipeline_name: string; status: string }[] }>(
        "/api/platforms/baidu-video/overview"
    );

    return response.data;
}

export async function getTruthSocialPipelineSummary() {

    const response = await api.get<TruthSocialOverviewResponse>(
        "/api/platforms/truthsocial/overview"
    );

    return response.data;
}

export async function getMastodonPipelineRuns() {
    return getCentralPipelineRuns('mastodon', '/api/platforms/mastodon/pipeline-runs');
}

export async function getTruthSocialPipelineRuns() {
    return getCentralPipelineRuns('truthsocial', '/api/platforms/truthsocial/pipeline-runs');
}

export async function getTiktokPipelineSummary() {

    const response = await api.get<TikTokOverviewResponse>(
        "/api/platforms/tiktok/overview"
    );

    return response.data;
}

export async function getTiktokPipelineRuns() {
    return getCentralPipelineRuns('tiktok', '/api/platforms/tiktok/pipeline-runs');
}

export async function getWeiboPipelineSummary() {

    const response = await api.get<WeiboOverviewResponse>(
        "/api/platforms/weibo/overview"
    );

    return response.data;
}

export async function getWeiboPipelineRuns() {

    return (await getCentralPipelineRuns("weibo", "/api/platforms/weibo/pipeline-runs")) as unknown as WeiboPipelineRun[];
}

export async function getChirpwirePipelineSummary() {

    const response = await api.get<ChirpwireOverviewResponse>(
        "/api/platforms/chirpwire/overview"
    );

    return response.data;
}

export async function getChirpwirePipelineRuns() {

    return (await getCentralPipelineRuns("chirpwire", "/api/platforms/chirpwire/pipeline-runs")) as unknown as ChirpwirePipelineRun[];
}

export async function getDiscordPipelineSummary() {
    const response = await api.get<DiscordOverviewResponse>(
        "/api/platforms/discord/overview"
    );
    return response.data;
}

export async function getElementPipelineSummary() {
    const response = await api.get<{ pipelines: any[]; executive: any }>(
        "/api/platforms/element/overview"
    );
    return response.data;
}

export async function getRocketChatPipelineSummary() {
    const response = await api.get<{ pipelines: any[]; executive: any }>(
        "/api/platforms/rocket-chat/overview"
    );
    return response.data;
}

export async function getTruecallerPipelineSummary() {
    const response = await api.get<{ pipelines: any[]; executive: any }>(
        "/api/platforms/truecaller/overview"
    );
    return response.data;
}

export async function getWechatPipelineSummary() {
    const response = await api.get<{ pipelines: any[]; executive: any }>(
        "/api/platforms/wechat/overview"
    );
    return response.data;
}
export async function getProcessPipelineSummary() {
    const response = await api.get(
        "/api/system/process-pipeline-summary"
    );
    return response.data;
}

export async function getProcessPipelineHistory(limit: number = 10) {
    const response = await api.get(
        `/api/system/process-pipeline-history?limit=${limit}`
    );
    return response.data;
}