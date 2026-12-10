export interface Channel {

    id: number;

    name: string;

    url: string;

    // Absent when the channel was saved without an ID (it is optional).
    channel_id?: string;

    enabled: boolean;

}