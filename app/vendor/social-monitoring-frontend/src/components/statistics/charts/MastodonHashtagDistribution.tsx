import RankedBarList from "./RankedBarList";

interface Props {
    title?: string;
    data: {
        hashtag: string;
        posts: number;
    }[];
}

export default function MastodonHashtagDistribution({ data }: Props) {
    return (
        <RankedBarList
            items={data.map((d) => ({ label: d.hashtag, value: d.posts }))}
            unit="posts"
        />
    );
}
