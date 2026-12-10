import type { ReactNode } from "react";

import YouTubeIcon from "@mui/icons-material/YouTube";
import LinkedInIcon from "@mui/icons-material/LinkedIn";
import CameraAltRoundedIcon from "@mui/icons-material/CameraAltRounded";
import PublicRoundedIcon from "@mui/icons-material/PublicRounded";
import FacebookIcon from "@mui/icons-material/Facebook";
import InstagramIcon from "@mui/icons-material/Instagram";
import TelegramIcon from "@mui/icons-material/Telegram";
import RedditIcon from "@mui/icons-material/Reddit";
import PinterestIcon from "@mui/icons-material/Pinterest";
import XIcon from "@mui/icons-material/X";
import { WhatsApp as WhatsAppIcon } from "@mui/icons-material";
import ForumRoundedIcon from "@mui/icons-material/ForumRounded";
import SmartDisplayRoundedIcon from "@mui/icons-material/SmartDisplayRounded";
import SportsEsportsRoundedIcon from "@mui/icons-material/SportsEsportsRounded";
import PhotoLibraryRoundedIcon from "@mui/icons-material/PhotoLibraryRounded";

export interface PlatformMeta {
    label: string;
    icon: ReactNode;
}

// Lookup map (not an exhaustive switch) so a new platform showing up from the
// backend doesn't require editing every call site - just add an entry here.
// Anything not listed falls back to a generic icon with its raw platform
// string as the label.
const KNOWN_PLATFORMS: Record<string, PlatformMeta> = {
    discord: {
        label: "Discord",
        icon: <SportsEsportsRoundedIcon fontSize="small" />,
    },

    youtube: {
        label: "YouTube",
        icon: <YouTubeIcon fontSize="small" />,
    },

    linkedin: {
        label: "LinkedIn",
        icon: <LinkedInIcon fontSize="small" />,
    },

    snapchat: {
        label: "Snapchat",
        icon: <CameraAltRoundedIcon fontSize="small" />,
    },

    facebook: {
        label: "Facebook",
        icon: <FacebookIcon fontSize="small" />,
    },

    instagram: {
        label: "Instagram",
        icon: <InstagramIcon fontSize="small" />,
    },

    telegram: {
        label: "Telegram",
        icon: <TelegramIcon fontSize="small" />,
    },

    whatsapp: {
        label: "WhatsApp",
        icon: <WhatsAppIcon fontSize="small" />,
    },

    reddit: {
        label: "Reddit",
        icon: <RedditIcon fontSize="small" />,
    },

    pinterest: {
        label: "Pinterest",
        icon: <PinterestIcon fontSize="small" />,
    },

    twitter: {
        label: "Twitter (X)",
        icon: <XIcon fontSize="small" />,
    },

    truthsocial: {
        label: "Truth Social",
        icon: <ForumRoundedIcon fontSize="small" />,
    },

    // ---------------------------------------------------------
    // BAIDU VIDEO
    // ---------------------------------------------------------
    "baidu-video": {
        label: "Baidu Video",
        icon: <SmartDisplayRoundedIcon fontSize="small" />,
    },

    // ---------------------------------------------------------
    // BAIDU IMAGE
    // ---------------------------------------------------------
    "baidu-image": {
        label: "Baidu Image",
        icon: <PhotoLibraryRoundedIcon fontSize="small" />,
    },

    wechat: {
        label: "WeChat",
        icon: <ForumRoundedIcon fontSize="small" />,
    },

};

export function getPlatformMeta(platform: string): PlatformMeta {

    const normalizedPlatform = platform.toLowerCase();

    const known = KNOWN_PLATFORMS[normalizedPlatform];

    if (known) {
        return known;
    }

    return {
        label: platform,
        icon: <PublicRoundedIcon fontSize="small" />,
    };
}