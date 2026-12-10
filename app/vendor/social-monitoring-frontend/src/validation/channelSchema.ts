import { z } from "zod";

export const channelSchema = z.object({

    name: z

        .string()

        .trim()

        .min(1, "Channel name is required")

        .max(100),

    url: z
    .string()
    .trim()
    .url("Enter a valid URL")
    .refine(
        (value) => {
            try {
                const hostname = new URL(value).hostname.toLowerCase();
                return (
                    hostname.includes("youtube.com") ||
                    hostname.includes("youtu.be")
                );
            } catch {
                return false;
            }
        },
        {
            message: "Must be a valid YouTube URL",
        }
    ),

    // Optional: the channel is scraped from its URL.
    channelId: z

        .string()

        .trim()

        .max(100),

});

export type ChannelFormData =
    z.infer<typeof channelSchema>;