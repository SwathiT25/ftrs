import RankedBarList from "./RankedBarList";

interface Props {
    data: {
        keyword: string;
        posts: number;
    }[];
}

export default function WeiboKeywordDistribution({ data }: Props) {
    return (
        <RankedBarList
            items={data.map((d) => ({ label: d.keyword, value: d.posts }))}
            unit="posts"
        />
    );
}
