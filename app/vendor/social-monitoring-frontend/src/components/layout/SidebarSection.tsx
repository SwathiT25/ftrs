import { Box, Typography, Collapse } from "@mui/material";
import SidebarItem from "./SidebarItem";
import type { NavigationItem } from "../../config/navigation";
import { useState } from "react";
import { useLocation } from "react-router-dom";

interface NavNodeProps {
    item: NavigationItem;
    level?: number;
    isCollapsed?: boolean;
    onExpandSidebar?: () => void;
}

function NavNode({ item, level = 0, isCollapsed = false, onExpandSidebar }: NavNodeProps) {
    const location = useLocation();
    const hasChildren = Boolean(item.children && item.children.length > 0);

    // Auto-expand if active subroute
    const isUnderPath = Boolean(
        item.path && location.pathname.startsWith(item.path)
    );

    const [open, setOpen] = useState<boolean>(() => {
        // By default open Data Dashboard and Platforms if navigating inside them
        if (item.label === "Data Dashboard") return true;
        if (item.label === "Platforms" && location.pathname !== "/dashboard") return true;
        return isUnderPath;
    });

    const handleClick = () => {
        if (isCollapsed) {
            // If collapsed and clicked an expandable item, expand the whole sidebar
            if (hasChildren && onExpandSidebar) {
                onExpandSidebar();
                setOpen(true);
            }
            return;
        }

        if (hasChildren) {
            setOpen((prev) => !prev);
        }
    };

    return (
        <Box>
            <SidebarItem
                icon={item.icon}
                label={item.label}
                path={hasChildren ? undefined : item.path}
                active={item.active}
                indent={level}
                hasChildren={hasChildren}
                expanded={open}
                badge={item.badge}
                isCollapsed={isCollapsed}
                onClick={handleClick}
            />

            {hasChildren && !isCollapsed && (
                <Collapse in={open} timeout="auto" unmountOnExit>
                    <Box sx={{ display: "flex", flexDirection: "column" }}>
                        {item.children?.map((child) => (
                            <NavNode
                                key={child.label}
                                item={child}
                                level={level + 1}
                                isCollapsed={isCollapsed}
                                onExpandSidebar={onExpandSidebar}
                            />
                        ))}
                    </Box>
                </Collapse>
            )}
        </Box>
    );
}

interface SidebarSectionProps {
    title?: string;
    items: NavigationItem[];
    isCollapsed?: boolean;
    onExpandSidebar?: () => void;
}

export default function SidebarSection({
    title,
    items,
    isCollapsed = false,
    onExpandSidebar,
}: SidebarSectionProps) {
    return (
        <Box sx={{ mt: title && !isCollapsed ? 1.5 : 0.5 }}>
            {title && !isCollapsed && (
                <Typography
                    variant="overline"
                    sx={{
                        px: 2,
                        py: 0.5,
                        display: "block",
                        fontSize: "0.7rem",
                        fontWeight: 700,
                        letterSpacing: "0.1em",
                        color: "text.secondary",
                    }}
                >
                    {title}
                </Typography>
            )}

            <Box sx={{ mt: 0.25 }}>
                {items.map((item) => (
                    <NavNode
                        key={item.label}
                        item={item}
                        level={0}
                        isCollapsed={isCollapsed}
                        onExpandSidebar={onExpandSidebar}
                    />
                ))}
            </Box>
        </Box>
    );
}
