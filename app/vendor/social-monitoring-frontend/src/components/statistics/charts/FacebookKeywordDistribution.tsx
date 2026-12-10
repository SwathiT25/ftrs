import RankedBarList from "./RankedBarList";

interface Props {
    title?: string;
    data: {
        keyword: string;
        posts: number;
    }[];
}

export default function FacebookKeywordDistribution({ data }: Props) {
    return (
        <RankedBarList
            items={data.map((d) => ({ label: d.keyword, value: d.posts }))}
            unit="posts"
        />
    );
}
