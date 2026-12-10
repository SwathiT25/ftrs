import RankedBarList from "../statistics/charts/RankedBarList";

interface Props {
    data: Record<string, any>[];
    /** Field holding the label, e.g. "keyword", "source", "category". */
    labelKey: string;
    emptyText?: string;
}

export default function BaiduVideoTopList({ data, labelKey, emptyText }: Props) {
    return (
        <RankedBarList
            items={data.map((d) => ({
                label: String(d[labelKey]),
                value: Number(d.videos) || 0,
            }))}
            unit="videos"
            emptyText={emptyText}
        />
    );
}
