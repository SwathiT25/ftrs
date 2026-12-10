import RankedBarList from "../statistics/charts/RankedBarList";

interface Props {
    data: Record<string, any>[];
    /** Field holding the label, e.g. "keyword", "source", "category". */
    labelKey: string;
    emptyText?: string;
}

export default function BaiduImageTopList({ data, labelKey, emptyText }: Props) {
    return (
        <RankedBarList
            items={data.map((d) => ({
                label: String(d[labelKey]),
                value: Number(d.images) || 0,
            }))}
            unit="images"
            emptyText={emptyText}
        />
    );
}
