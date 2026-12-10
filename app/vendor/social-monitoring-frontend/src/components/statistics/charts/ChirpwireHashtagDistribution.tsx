import RankedBarList from "./RankedBarList";

interface Props {
    data: {
        hashtag: string;
        posts: number;
    }[];
}

export default function ChirpwireHashtagDistribution({ data }: Props) {
    return (
        <RankedBarList
            items={data.map((d) => ({ label: d.hashtag, value: d.posts }))}
            unit="posts"
        />
    );
}
