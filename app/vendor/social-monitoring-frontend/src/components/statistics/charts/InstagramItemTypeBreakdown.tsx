import RankedBarList from "./RankedBarList";

interface Props {
    data: {
        item_type: string;
        runs: number;
        items_processed: number;
        posts_collected: number;
        comments_scraped: number;
        replies_scraped: number;
    }[];
}

const LABELS: Record<string, string> = {
    HASHTAG: "Hashtag Scraper",
    PROFILE: "Profile Scraper",
};

export default function InstagramItemTypeBreakdown({ data }: Props) {
    return (
        <RankedBarList
            items={data.map((d) => ({
                label: LABELS[d.item_type] ?? d.item_type,
                value: d.posts_collected,
                meta: `${d.comments_scraped.toLocaleString()} comments \u00b7 ${d.replies_scraped.toLocaleString()} replies`,
            }))}
            unit="posts"
        />
    );
}
