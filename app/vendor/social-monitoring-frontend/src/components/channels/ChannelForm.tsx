import {
    forwardRef,
    useEffect,
    useImperativeHandle,
} from "react";

import {
    Stack,
    TextField,
} from "@mui/material";

import { useForm } from "react-hook-form";
import { zodResolver } from "@hookform/resolvers/zod";
import { z } from "zod";

export interface ChannelFormValues {

    name: string;

    url: string;

    channelId: string;

}

export interface ChannelFormHandle {

    submit: () => void;

}

interface Props {

    defaultValues: ChannelFormValues;

    onValidSubmit: (values: ChannelFormValues) => void;

}

const schema = z.object({

    name: z.string().trim().min(1, "Channel name is required."),

    url: z.url("Enter a valid channel URL."),

    // Optional: the channel is scraped from its URL.
    channelId: z.string().trim().max(100),

});

const ChannelForm = forwardRef<ChannelFormHandle, Props>(function ChannelForm({

    defaultValues,
    onValidSubmit,

}, ref) {

    const {
        register,
        handleSubmit,
        reset,
        formState: { errors },
    } = useForm<ChannelFormValues>({

        resolver: zodResolver(schema),

        defaultValues,

    });

    useEffect(() => {

        reset(defaultValues);

    }, [defaultValues, reset]);

    useImperativeHandle(ref, () => ({

        submit: () => {

            void handleSubmit(onValidSubmit)();

        },

    }));

    return (

        <Stack spacing={2}>

            <TextField
                label="Channel Name"
                fullWidth
                {...register("name")}
                error={!!errors.name}
                helperText={errors.name?.message}
            />

            <TextField
                label="Channel URL"
                fullWidth
                {...register("url")}
                error={!!errors.url}
                helperText={errors.url?.message}
            />

            <TextField
                label="Channel ID (optional)"
                fullWidth
                {...register("channelId")}
                error={!!errors.channelId}
                helperText={
                    errors.channelId?.message ??
                    "Not needed for scraping - the channel is collected from its URL."
                }
            />

        </Stack>

    );

});

export default ChannelForm;
