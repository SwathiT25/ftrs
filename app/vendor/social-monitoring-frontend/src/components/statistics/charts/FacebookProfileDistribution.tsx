import RankedBarList from "./RankedBarList";

interface Props {
    title?: string;
    data: {
        profile: string;
        posts: number;
    }[];
}

export default function FacebookProfileDistribution({ data }: Props) {
    return (
        <RankedBarList
            items={data.map((d) => ({ label: d.profile, value: d.posts }))}
            unit="posts"
        />
    );
}
