import RankedBarList from "./RankedBarList";

interface Props {
    data: {
        username: string;
        runs: number;
        items_processed: number;
        tweets_collected: number;
        tweets_scraped: number;
    }[];
}

export default function TwitterTopProfilesChart({ data }: Props) {
    return (
        <RankedBarList
            items={data.map((d) => ({
                label: `@${d.username}`,
                value: d.tweets_collected,
            }))}
            unit="tweets"
        />
    );
}
