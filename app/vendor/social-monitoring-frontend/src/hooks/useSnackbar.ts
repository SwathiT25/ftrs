import { useState } from "react";

export function useSnackbar() {

    const [open, setOpen] = useState(false);

    const [message, setMessage] = useState("");

    const [severity, setSeverity] = useState<
        "success" | "error" | "warning" | "info"
    >("success");

    function showSnackbar(
        message: string,
        severity: "success" | "error" | "warning" | "info" = "success",
    ) {

        setMessage(message);
        setSeverity(severity);
        setOpen(true);

    }

    return {

        open,
        message,
        severity,
        setOpen,
        showSnackbar,

    };

}